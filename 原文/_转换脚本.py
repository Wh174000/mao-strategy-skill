# -*- coding: utf-8 -*-
"""EPUB -> per-article markdown converter for 毛泽东选集(全四卷).
Mechanical format conversion of the user's own EPUB file.

Structure ground truth:
  - nav.xhtml: file -> full display title (e.g. "二 调查就是解决问题")
  - span id="CHP{p}"            -> period divider
  - span id="CHP{p}-{a}"        -> article start
  - span id="CHP{p}-{a}-{s}"    -> section inside article (depth>=4 -> subsection)
  - headings without id         -> numeral prefixes / split titles (nav title wins)
  - files w/o h-tags: section title is a leading fully-bold short paragraph
"""
import re, os, sys, json
from pathlib import Path
from html.parser import HTMLParser
import xml.etree.ElementTree as ET

# 用法: python3 _转换脚本.py <输出目录=原文/> <EPUB解包后的EPUB目录>
# 先 unzip 原书 epub, 把其中的 EPUB/ 目录路径作为第二个参数传入
SRC = Path(sys.argv[2]) if len(sys.argv) > 2 else Path('epub/EPUB')
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path('原文')

VOL = {'C1': '第一卷', 'C2': '第二卷', 'C3': '第三卷', 'C4': '第四卷'}
PERIODS = {'第一次国内革命战争时期', '第二次国内革命战争时期', '抗日战争时期', '第三次国内革命战争时期'}
CJK = r'一-鿿　-〿＀-￯‘’“”'
BARE_ANCHOR = re.compile(r'^\s*(?:[\(（]\s*\d+\s*[\)）]|\[\s*\d+\s*\])\s*$')
ANNOT = re.compile(r'^\[\d+\]')
DATE = re.compile(r'^（[一二三四五六七八九〇零十].{0,40}）$')
FOOT = re.compile(r'\[\d+\]')

stats = {'bold_promoted': 0, 'title_dedup': 0}


def clean(text):
    text = re.sub(r'\s+', ' ', text).strip()
    prev = None
    while prev != text:
        prev = text
        text = re.sub(r'(?<=[%s])\s+(?=[%s])' % (CJK, CJK), '', text)
    return text


def title_clean(t):
    t = FOOT.sub('', re.sub(r'\s+', ' ', t).strip())
    return re.sub(r'^(第[一二三四五六七八九十百]+[章节篇])(?=\S)', r'\1 ', t)


def norm(t):
    return re.sub(r'\s+', '', FOOT.sub('', t))


class Extract(HTMLParser):
    """Events: ('h', tag, id, text) / ('p', bold_ratio, None, text)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.events = []
        self.cur = None
        self.buf = None
        self.hid = None
        self.depth = 0
        self.b_depth = 0
        self.span_stack = []
        self.bold_chars = 0
        self.all_chars = 0

    def _bold(self):
        return self.b_depth > 0 or any(self.span_stack)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if self.cur is None and tag in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'p'):
            self.cur = tag
            self.buf = []
            self.hid = None
            self.depth = 1
            self.b_depth = 0
            self.span_stack = []
            self.bold_chars = 0
            self.all_chars = 0
        elif self.cur is not None:
            if tag == self.cur:
                self.depth += 1
            if tag == 'span':
                if attrs.get('id', '').startswith('CHP') and self.hid is None:
                    self.hid = attrs['id']
                self.span_stack.append('font-weight' in attrs.get('style', '')
                                       and 'bold' in attrs.get('style', ''))
            elif tag == 'b':
                self.b_depth += 1
            elif tag == 'br':
                self.buf.append(' ')

    def handle_endtag(self, tag):
        if self.cur is not None:
            if tag == 'span' and self.span_stack:
                self.span_stack.pop()
            elif tag == 'b' and self.b_depth:
                self.b_depth -= 1
            if tag == self.cur:
                self.depth -= 1
                if self.depth == 0:
                    text = clean(''.join(self.buf))
                    if text:
                        if self.cur == 'p':
                            ratio = self.bold_chars / self.all_chars if self.all_chars else 0
                            self.events.append(('p', ratio, None, text))
                        else:
                            self.events.append(('h', self.cur, self.hid, text))
                    self.cur = None
                    self.buf = None

    def handle_data(self, data):
        if self.buf is not None:
            self.buf.append(data)
            if self.cur == 'p':
                n = len(data.strip())
                self.all_chars += n
                if self._bold():
                    self.bold_chars += n


def id_depth(hid):
    return len(hid[3:].split('-')) if hid else 0


def is_bold_heading_p(ev):
    """A paragraph that is actually a typeset section heading."""
    kind, ratio, _, text = ev
    return (kind == 'p' and ratio >= 0.8 and len(text) <= 40
            and not text.endswith(('。', '？', '！', '；', '：'))
            and not ANNOT.match(text) and not DATE.match(text)
            and not BARE_ANCHOR.match(text))


def main():
    nav_raw = (SRC / 'nav.xhtml').read_text(encoding='utf-8')
    nav = {}
    for m in re.finditer(r'<a href="xhtml/([^"]+)">([^<]+)</a>', nav_raw):
        nav.setdefault(m.group(1), title_clean(m.group(2)))

    opf = ET.parse(SRC / 'package.opf')
    ns = {'o': 'http://www.idpf.org/2007/opf'}
    manifest = {it.get('id'): it.get('href') for it in opf.getroot().findall('.//o:item', ns)}
    spine = [manifest[ir.get('idref')] for ir in opf.getroot().findall('.//o:itemref', ns)]

    articles = []
    current = None
    period = None
    vol = None
    warnings = []

    def new_article(v, p, title):
        nonlocal current
        current = {'vol': v, 'period': p, 'title': title_clean(title),
                   'date': None, 'blocks': []}
        articles.append(current)

    def add_section(title, lvl):
        if current is None:
            warnings.append('section w/o article: %r' % title)
            return None
        t = title_clean(title)
        current['blocks'].append(('sec', lvl, t))
        return t

    def add_para(text):
        if current is None:
            warnings.append('orphan paragraph: %r' % text[:30])
            return
        if current['date'] is None and not current['blocks'] and DATE.match(text):
            current['date'] = text
            return
        current['blocks'].append(('p', 0, text))

    for href in spine:
        name = os.path.basename(href)
        if not href.startswith('xhtml/'):
            continue
        if re.search(r'cover|Copyright|nav', name, re.I):
            continue
        m = re.match(r'(C\d)-', name)
        if not m:
            continue
        v = VOL.get(m.group(1))
        if v != vol:
            vol = v
            period = None
            current = None
        nav_title = nav.get(name)
        ex = Extract()
        ex.feed((SRC / href).read_text(encoding='utf-8'))
        # drop bare anchor junk paragraphs everywhere first
        events = [e for e in ex.events if not (e[0] == 'p' and BARE_ANCHOR.match(e[3]))]

        lead = []
        rest_i = 0
        for i, ev in enumerate(events):
            if ev[0] == 'h':
                lead.append(ev)
                rest_i = i + 1
            else:
                break
        rest = events[rest_i:]

        lead_depths = [id_depth(e[2]) for e in lead]
        added_title = None   # title of section/article opened by this file's head

        if (nav_title in PERIODS) or (1 in lead_depths):
            period = nav_title or (lead[0][3] if lead else period)
            current = None
            for ev in rest:
                if ev[0] == 'p':
                    warnings.append('content in period file %s: %r' % (name, ev[3][:20]))
            continue

        role = None
        if 2 in lead_depths:
            role = 'article'
            new_article(v, period, nav_title or lead[lead_depths.index(2)][3])
            added_title = current['title']
            for e in lead:
                if id_depth(e[2]) >= 3:
                    added_title = add_section(e[3], 2 if id_depth(e[2]) == 3 else 3)
        elif lead or nav_title:
            role = 'section'
            depth3 = [e for e in lead if id_depth(e[2]) >= 3]
            lvl = 3 if (depth3 and id_depth(depth3[0][2]) >= 4) else 2
            title = nav_title or ' '.join(e[3] for e in lead)
            if title:
                added_title = add_section(title, lvl)
        else:
            # no headings, not in nav: bold leading paragraph is the heading
            if rest and current is not None and is_bold_heading_p(rest[0]):
                added_title = add_section(rest[0][3], 3)
                rest = rest[1:]
                stats['bold_promoted'] += 1

        # drop a bold paragraph that merely repeats the title we just added
        if added_title and rest and is_bold_heading_p(rest[0]) \
                and norm(rest[0][3]) and norm(rest[0][3]) in norm(added_title):
            rest = rest[1:]
            stats['title_dedup'] += 1

        intra_lvl = 2 if role == 'article' else 3
        for ev in rest:
            if ev[0] == 'p':
                add_para(ev[3])
            else:
                d = id_depth(ev[2])
                if d == 2:
                    new_article(v, period, ev[3])
                elif d >= 3:
                    add_section(ev[3], 2 if d == 3 else 3)
                else:
                    add_section(ev[3], intra_lvl)

    for a in articles:
        blocks = a['blocks']
        i = len(blocks)
        while i > 0 and blocks[i - 1][0] == 'p' and ANNOT.match(blocks[i - 1][2]):
            i -= 1
        if i < len(blocks):
            blocks.insert(i, ('sec', 2, '注释'))

    toc = {}
    seen = {}
    for a in articles:
        vdir = OUT / a['vol']
        vdir.mkdir(parents=True, exist_ok=True)
        idx = seen.setdefault(a['vol'], 0) + 1
        seen[a['vol']] = idx
        safe = re.sub(r'[\/\\:*?"<>|#^\[\]]', '', a['title']).replace(' ', '')
        fname = f'{idx:02d}-{safe}.md'
        lines = ['---',
                 f'卷: {a["vol"]}',
                 f'时期: {a["period"] or ""}',
                 f'篇序: {idx}',
                 f'篇名: "{a["title"]}"',
                 f'日期: "{a["date"] or ""}"',
                 '类型: 毛选原文',
                 '---', '',
                 f'# {a["title"]}', '']
        if a['date']:
            lines += [a['date'], '']
        for kind, lvl, text in a['blocks']:
            if kind == 'sec':
                lines += ['#' * (lvl + 1) + ' ' + text, '']
            else:
                lines += [text, '']
        (vdir / fname).write_text('\n'.join(lines), encoding='utf-8')
        toc.setdefault(a['vol'], []).append({
            'idx': idx, 'title': a['title'], 'period': a['period'],
            'date': (a['date'] or '').strip('（）'), 'file': f'{a["vol"]}/{fname}',
            'sections': [t for k, l, t in a['blocks'] if k == 'sec' and l == 2 and t != '注释'],
            'chars': sum(len(t) for k, l, t in a['blocks'] if k == 'p'),
        })

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / '_toc.json').write_text(json.dumps(toc, ensure_ascii=False, indent=1), encoding='utf-8')

    expect = {'第一卷': 18, '第二卷': 40, '第三卷': 31, '第四卷': 70}
    total_chars = 0
    for vname in ['第一卷', '第二卷', '第三卷', '第四卷']:
        arts = toc.get(vname, [])
        ch = sum(x['chars'] for x in arts)
        total_chars += ch
        flag = 'OK' if len(arts) == expect[vname] else f'EXPECTED {expect[vname]}!'
        print(f'{vname}: {len(arts)} 篇 [{flag}], {ch} chars')
    print('total chars:', total_chars, '| stats:', stats)
    print('warnings:', len(warnings))
    for w in warnings[:20]:
        print('  !', w)


if __name__ == '__main__':
    main()
