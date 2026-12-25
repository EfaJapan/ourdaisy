#!/usr/bin/env python3
"""図書館の「本のページ」をつくる（検索サイトから来てもらうための、登録なしで見られる静的なページ）

  python3 tools/build_pages.py [--tsv 一覧のファイル] [--force]

つくるもの
  books/index.html            本の一覧（言語ごと）
  books/<言語>/index.html     言語ごとの本の一覧（ne・vi など。本が1冊もない言語はつくらない）
  books/BOOK-xxx/index.html   1冊ごとのページ
  books/img/BOOK-xxx.jpg      表紙（一覧の画像を小さくしたもの）
  sitemap.xml                 サイト地図（中身が変わったページだけ lastmod が新しくなる）
  tools/pages_state.json      前回の中身の控え（変わったページを見分けるため）

本の中身・読み上げの音声は出さない。出すのは、図書館GAS の一覧（action=tsv。通行証なしで読める範囲）にあるものだけ。
毎日 .github/workflows/book-pages.yml が動かす。一覧から外れた本のページは消える。
変わったページのアドレスは、環境変数 CHANGED_FILE のファイルに書き出す（IndexNow で知らせるため）。
"""
import datetime as dt
import hashlib
import html
import io
import json
import os
import re
import shutil
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / 'books'
STATE = ROOT / 'tools' / 'pages_state.json'
SITE = 'https://ourdaisy.efa-japan.org/'
JST = dt.timezone(dt.timedelta(hours=9))
MAX_DROP = 0.2          # 前回より2割を超えて減ったら、一覧の読みそこないとみて止める
COVER_W = 480

# 一覧の Language の頭 → アドレス・lang 属性・日本語の名前・別の呼び方・その言語の名前・英語名
LANGS = [
    ('Nepali', 'ne', 'ne', 'ネパール語', '', 'नेपाली', 'Nepali'),
    ('Vietnamese', 'vi', 'vi', 'ベトナム語', '', 'Tiếng Việt', 'Vietnamese'),
    ('Tagalog', 'tl', 'tl', 'タガログ語', 'フィリピノ語', 'Tagalog', 'Tagalog (Filipino)'),
    ('Portuguese', 'pt', 'pt', 'ポルトガル語', '', 'Português', 'Portuguese'),
    ('Spanish', 'es', 'es', 'スペイン語', '', 'Español', 'Spanish'),
    ('Indonesian', 'id', 'id', 'インドネシア語', '', 'Bahasa Indonesia', 'Indonesian'),
    ('Myanmar', 'my', 'my', 'ミャンマー語', 'ビルマ語', 'မြန်မာဘာသာ', 'Burmese (Myanmar)'),
    ('Khmer', 'km', 'km', 'クメール語', 'カンボジア語', 'ភាសាខ្មែរ', 'Khmer (Cambodian)'),
    ('Lao', 'lo', 'lo', 'ラオス語', 'ラオ語', 'ພາສາລາວ', 'Lao'),
    ('Thai', 'th', 'th', 'タイ語', '', 'ภาษาไทย', 'Thai'),
    ('Sinhala', 'si', 'si', 'シンハラ語', 'スリランカのことば', 'සිංහල', 'Sinhala'),
    ('Hindi', 'hi', 'hi', 'ヒンディー語', '', 'हिन्दी', 'Hindi'),
    ('Chinese', 'zh', 'zh-Hans', '中国語', '簡体字', '中文', 'Chinese'),
]
AGES = {'A1': ('就学前（3〜5歳）', '3-5'), 'A2': ('小学1・2年生', '6-8'), 'A3': ('小学3・4年生', '8-10'),
        'A4': ('小学5・6年生', '10-12'), 'A5': ('中学生以上', '12-'), 'A6': ('だれでも', '')}
NOT_PICTURE_BOOK = {'History & Society', 'Learning & Education', 'Language Learning'}

esc = lambda s: html.escape(str(s or ''), quote=True)


def fetch(url, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (book-pages)'})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(3 * (i + 1))


def load_tsv(path):
    if path:
        raw = Path(path).read_text(encoding='utf-8')
    else:   # アドレスは index.html の SITE_CONFIG.GAS_URL を使う（2か所に書かない）
        m = re.search(r"GAS_URL:\s*'(https://script\.google\.com/[^']+)'", (ROOT / 'index.html').read_text(encoding='utf-8'))
        raw = fetch(m.group(1) + '?action=tsv').decode('utf-8')
    return json.loads(raw)['tsv']


def parse(tsv):
    lines = tsv.strip().split('\n')
    head = lines[0].split('\t')
    groups = {}
    for ln in lines[1:]:
        r = {k: re.sub(r'\s+', ' ', v).strip() for k, v in zip(head, ln.split('\t'))}
        m = re.fullmatch(r'(BOOK-\d{3,})-(MT|EJ|SJ)', r.get('ID', ''))
        if m and r.get('Title'):
            groups.setdefault(m.group(1), {})[m.group(2)] = r
    books = []
    for key in sorted(groups):
        vers = groups[key]
        r = vers.get('MT') or vers.get('EJ') or vers.get('SJ')
        lang = next((l for l in LANGS if r['Language'].startswith(l[0])), None)
        if not lang:
            print('知らない言語なので飛ばす：', key, r['Language'])
            continue
        title, jp = r['Title'], r.get('Title_JP') or r['Title']
        opening = r.get('Description_EN', '')
        if opening.startswith(title):
            opening = opening[len(title):].lstrip(' 　:：។.-–—|')
        age = re.match(r'A\d', r.get('Age_Group', ''))
        cid = re.search(r'[?&]id=([\w-]{20,})|/d/([\w-]{20,})', r.get('Cover_Image', ''))
        books.append({
            'id': key, 'title': title, 'jp': jp, 'lang': lang, 'vers': [v for v in ('MT', 'EJ', 'SJ') if v in vers],
            'desc': re.sub(r'（[A-Za-z() ]+\+[^）]*）$', '', r.get('Description_JP', '')), 'opening': opening,
            'author': r.get('Author', ''), 'illust': r.get('Illustrator', ''), 'pub': r.get('Publisher', ''),
            'pages': r.get('Pages', '') if r.get('Pages', '').isdigit() else '',
            'age': AGES.get(age.group(0)) if age else None, 'added': r.get('Date_Added', '')[:10],
            'kind': '本' if r.get('Category') in NOT_PICTURE_BOOK else '絵本',
            'cover': (cid.group(1) or cid.group(2)) if cid else '',
        })
    return books


def covers(books, state):
    """表紙をそろえる。ドライブの画像が変わったものだけ取り直す。取れなければ共通の画像を使い、次の回にやり直す"""
    from PIL import Image
    (OUT / 'img').mkdir(parents=True, exist_ok=True)
    have = state.setdefault('covers', {})

    def get(b):
        p = OUT / 'img' / (b['id'] + '.jpg')
        if b['cover'] and not (p.exists() and have.get(b['id']) == b['cover']):
            try:
                im = Image.open(io.BytesIO(fetch('https://drive.usercontent.google.com/download?id=%s&export=view' % b['cover']))).convert('RGBA')
                im = Image.alpha_composite(Image.new('RGBA', im.size, 'white'), im).convert('RGB')
                im.thumbnail((COVER_W, COVER_W * 2), Image.LANCZOS)
                im.save(p, 'JPEG', quality=80, optimize=True, progressive=True)
                have[b['id']] = b['cover']
            except Exception as e:
                print('表紙を取れなかった：', b['id'], e)
        b['img'] = 'books/img/%s.jpg' % b['id'] if p.exists() else ''
        if p.exists():
            with Image.open(p) as im:
                b['w'], b['h'] = im.size

    with ThreadPoolExecutor(6) as ex:
        list(ex.map(get, books))
    ids = {b['id'] for b in books}
    for p in (OUT / 'img').glob('*.jpg'):
        if p.stem not in ids:
            p.unlink()
            have.pop(p.stem, None)


CSS = '''
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:"Hiragino Maru Gothic ProN","BIZ UDPGothic","Noto Sans JP",Meiryo,sans-serif;background:#F7FBFF;color:#1A2E45;line-height:1.8;font-size:16px}
a{color:#0065A4}
.top{background:#004070}.top a{display:block;max-width:980px;margin:0 auto;padding:12px 18px;color:#fff;font-weight:700;text-decoration:none}
.top small{display:block;font-size:13px;font-weight:400}
main{max-width:980px;margin:0 auto;padding:14px 18px 48px}
.crumb{font-size:14px;margin-bottom:14px}.crumb span{color:#546E7A}
h1{font-size:clamp(23px,5vw,32px);line-height:1.45;color:#004070}
h1 .o,h1 .j{display:block}h1 .j{font-size:.72em}
h2{font-size:20px;color:#004070;margin:36px 0 10px;line-height:1.5}
p+p{margin-top:10px}
.en{font-size:14px;color:#546E7A}
.book{display:grid;grid-template-columns:minmax(0,260px) minmax(0,1fr);gap:28px;align-items:start}
.cover{width:100%;height:auto;border-radius:12px;box-shadow:0 4px 18px rgba(0,64,112,.16);background:#fff}
.tags{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0;list-style:none}
.tags li{background:#E6F2FA;color:#004070;border-radius:8px;padding:3px 10px;font-size:14px}
.cta{display:flex;flex-wrap:wrap;gap:10px;margin:18px 0 8px}
.btn{display:inline-block;border-radius:14px;padding:12px 22px;font-weight:700;font-size:17px;line-height:1.4;text-decoration:none;border:2px solid #0065A4;color:#0065A4;background:#fff}
.btn.main{background:#0065A4;color:#fff}.btn small{display:block;font-size:13px;font-weight:400}
.btn:focus-visible,a:focus-visible{outline:3px solid #F39800;outline-offset:2px}
.open{background:#fff;border:1px solid #B8D9F0;border-radius:12px;padding:14px 16px;font-size:17px}
dl{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:4px 16px;font-size:15px}dt{color:#546E7A}
.list{list-style:none;display:grid;grid-template-columns:repeat(auto-fill,minmax(165px,1fr));gap:18px}
.list a{display:block;text-decoration:none;color:inherit}
.list img{width:100%;height:auto;aspect-ratio:4/5;object-fit:contain;background:#fff;border-radius:10px;border:1px solid #D8E8F3}
.list b{display:block;line-height:1.5;margin-top:6px;color:#004070}.list span{display:block;font-size:14px;color:#546E7A;line-height:1.5}
.langs{list-style:none;display:flex;flex-wrap:wrap;gap:10px}.langs a{display:block;background:#fff;border:2px solid #B8D9F0;border-radius:12px;padding:7px 14px;text-decoration:none;font-weight:700}
.langs small{font-weight:400;color:#546E7A}
ul.dots{padding-left:1.3em}
footer{background:#004070;color:#fff;padding:22px 18px;font-size:14px;text-align:center}footer a{color:#fff}
@media(max-width:680px){.book{grid-template-columns:1fr}.book .cover{max-width:220px;display:block;margin:0 auto}.cta .btn{width:100%;text-align:center}}
'''.strip()


def page(path, title, desc, body, crumbs, ld, image='', lang_alt=''):
    """crumbs: [(名前, 図書館の頭からの道)]。最後が今のページ"""
    up = '../' * path.count('/')
    url = SITE + path
    img = SITE + (image or 'icons/og-image.jpg')
    bc = {'@type': 'BreadcrumbList', 'itemListElement': [
        {'@type': 'ListItem', 'position': i + 1, 'name': n, 'item': SITE + p} for i, (n, p) in enumerate(crumbs)]}
    data = json.dumps({'@context': 'https://schema.org', '@graph': ld + [bc]}, ensure_ascii=False).replace('<', '\\u003c')
    nav = ' › '.join('<span aria-current="page">%s</span>' % esc(n) if i == len(crumbs) - 1 else '<a href="%s">%s</a>' % (up + p, esc(n))
                     for i, (n, p) in enumerate(crumbs))
    return f'''<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<meta name="description" content="{esc(desc)}">
<link rel="canonical" href="{esc(url)}">
<meta property="og:type" content="website">
<meta property="og:site_name" content="OurDAISY（認定NPO法人エファジャパン）">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(desc)}">
<meta property="og:url" content="{esc(url)}">
<meta property="og:image" content="{esc(img)}">
<meta property="og:locale" content="ja_JP">
<meta name="twitter:card" content="summary_large_image">
<meta name="theme-color" content="#004070">
<link rel="icon" type="image/png" href="{up}favicon.png">
<link rel="stylesheet" href="{up}books/style.css">
<script type="application/ld+json">{data}</script>
</head>
<body>
<header class="top"><a href="{up}">OurDAISY 多言語デジタル絵本図書館<small>母語とやさしい日本語で読む、音声つきの無料の電子図書館</small></a></header>
<main>
<nav class="crumb" aria-label="いまの場所">{nav}</nav>
{body}
</main>
<footer><p>運営：<a href="https://www.efa-japan.org/">認定NPO法人エファジャパン</a></p><p><a href="{up}">図書館のトップ</a> ／ <a href="{up}books/">本の一覧</a> ／ <a href="https://efajapan.github.io/ourdaisy-studio/">本づくりのボランティア</a></p></footer>
</body>
</html>
'''


def cut(s, n):
    return s if len(s) <= n else s[:n - 1].rstrip('、。 ') + '…'


def lname(l):
    return l[3] + ('（%s）' % l[4] if l[4] else '')


def card(b, up, show_lang=False):
    img = '<img loading="lazy" src="%s" alt="" width="%d" height="%d">' % (up + b['img'], b['w'], b['h']) if b['img'] else ''
    age = b['age'][0] if b['age'] else ''
    return '<li><a href="%sbooks/%s/">%s<b>%s</b><span lang="%s">%s</span><span>%s</span></a></li>' % (
        up, b['id'], img, esc(b['jp']), b['lang'][2], esc(b['title']), esc(b['lang'][3] if show_lang else age))


def book_page(b, same, words, video):
    l = b['lang']
    up = '../../'
    path = 'books/%s/' % b['id']
    ver_txt = {'MT': '%sだけ' % l[3], 'EJ': '%s＋やさしい日本語（ふりがなつき）' % l[3], 'SJ': '%s＋日本語' % l[3]}
    opens = next(v for v in ('EJ', 'SJ', 'MT') if v in b['vers'])
    read = '%s?book=%s-%s&amp;from=page' % (up, b['id'], opens)
    names = '%s（%s）' % (b['jp'], b['title']) if b['jp'] != b['title'] else b['jp']
    title = '%s｜%sの%s・日本語つき・音声つき・無料 OurDAISY' % (names, l[3], b['kind'])
    desc = cut(b['desc'], 80) + '%sとやさしい日本語・日本語で読める、音声つきの無料の電子%s。' % (l[3], '絵本' if b['kind'] == '絵本' else '図書')
    tags = [l[3], '音声つき', '無料'] + ([b['age'][0]] if b['age'] else []) + ([b['pages'] + 'ページ'] if b['pages'] else [])
    credit = ''.join('<dt>%s</dt><dd>%s</dd>' % (k, esc(v)) for k, v in (('文', b['author']), ('絵', b['illust']), ('出版', b['pub'])) if v)
    img = '<img class="cover" src="%s" width="%d" height="%d" alt="%s">' % (up + b['img'], b['w'], b['h'], esc('『%s』の表紙' % b['jp'])) if b['img'] else ''
    w = lambda k: words.get(k, '')
    native = ''
    if w('Text highlights in sync with the audio voice.') and w('This library is completely free. No payment needed!'):
        native = '<p lang="%s">%s %s</p>' % (l[2], esc(w('This library is completely free. No payment needed!')), esc(w('Text highlights in sync with the audio voice.')))
    main_small = '<small lang="%s">%s</small>' % (l[2], esc(w('Read'))) if w('Read') else ''
    vid = '<a class="btn" href="%s" rel="noopener">動画で聞く<small>YouTube</small></a>' % esc(video) if video else ''
    others = ''.join(card(x, up) for x in same)
    body = f'''<article>
<div class="book">
<div>{img}</div>
<div>
<h1><span class="o" lang="{l[2]}">{esc(b['title'])}</span><span class="j">{esc(b['jp'])}</span></h1>
<ul class="tags">{''.join('<li>%s</li>' % esc(t) for t in tags)}</ul>
<p>{esc(b['desc'])}</p>
<div class="cta"><a class="btn main" href="{read}">この本を読む{main_small}</a><a class="btn" href="{read}&amp;register">はじめての方：無料の会員登録<small>約2分・アプリは不要</small></a>{vid}</div>
<p class="en">Free {esc(l[6])}–Japanese digital book with audio. Free registration is required to read.</p>
</div>
</div>
''' + (f'''<h2>はじまりの文（{esc(l[3])}）</h2>
<p class="open" lang="{l[2]}">{esc(b['opening'])}</p>
''' if b['opening'] else '') + f'''<h2>この本の読みかた</h2>
<ul class="dots">{''.join('<li>%s</li>' % esc(ver_txt[v]) for v in b['vers'])}</ul>
<p>声に合わせて文が光るので、文字を読むのがむずかしい子どもも、家族といっしょに楽しめます。スマートフォン・タブレット・パソコンの画面で、そのまま読めます。</p>
{native}
<h2>この本について</h2>
<dl><dt>ことば</dt><dd>{esc(lname(l))}・日本語</dd>{credit}<dt>日本語訳・音声</dt><dd>エファジャパン（声は合成音声）</dd></dl>
''' + (f'<h2>{esc(l[3])}のほかの本</h2>\n<ul class="list">{others}</ul>\n' if others else '') + f'''<p style="margin-top:18px"><a href="{up}books/{l[1]}/">{esc(l[3])}の本をぜんぶ見る</a></p>
</article>'''
    ld = {'@type': 'Book', '@id': SITE + path, 'url': SITE + path, 'name': b['title'], 'alternateName': b['jp'], 'description': b['desc'],
          'inLanguage': [l[2], 'ja'], 'bookFormat': 'https://schema.org/EBook', 'isAccessibleForFree': True,
          'accessibilityFeature': ['synchronizedAudioText', 'readingOrder'], 'accessMode': ['textual', 'visual', 'auditory'],
          'provider': {'@type': 'NGO', 'name': '認定NPO法人エファジャパン', 'url': 'https://www.efa-japan.org/'}}
    if b['img']:
        ld['image'] = SITE + b['img']
    if b['author']:
        ld['author'] = {'@type': 'Person' if b['author'] not in (b['pub'], 'United Nations') else 'Organization', 'name': b['author']}
    if b['illust']:
        ld['illustrator'] = {'@type': 'Person', 'name': b['illust']}
    if b['pages']:
        ld['numberOfPages'] = int(b['pages'])
    if b['age'] and b['age'][1]:
        ld['typicalAgeRange'] = b['age'][1]
    return path, page(path, title, desc, body, [('OurDAISY', ''), ('本の一覧', 'books/'), (l[3], 'books/%s/' % l[1]), (b['jp'], path)], [ld], b['img'])


def lang_links(langs, up, cur=''):
    return '<ul class="langs">%s</ul>' % ''.join(
        '<li><a href="%sbooks/%s/"><span lang="%s">%s</span> <small>%s・%d冊</small></a></li>' % (up, l[1], l[2], esc(l[5]), esc(l[3]), n)
        for l, n in langs if l[1] != cur)


def lang_page(l, books, langs, intro, words):
    up, path, n = '../../', 'books/%s/' % l[1], len(books)
    title = '%sの絵本 %d冊｜日本語つき・音声つき・無料で読める OurDAISY（%s）' % (lname(l), n, l[5])
    desc = '%sの絵本を、やさしい日本語・日本語といっしょに無料で読めます。声に合わせて文が光る音声つきの電子絵本 %d冊。家庭、母語教室、日本語教室、学校の読み聞かせに。%s' % (lname(l), n, intro)
    ages = [(a, [b for b in books if b['age'] and b['age'][0] == a]) for a, _ in AGES.values()]
    rest = [b for b in books if not b['age']]
    lists = ''.join('<h2>%s（%d冊）</h2>\n<ul class="list">%s</ul>\n' % (esc(a), len(bs), ''.join(card(b, up) for b in bs))
                    for a, bs in ages + [('そのほか', rest)] if bs)
    reg = words.get('Welcome! Please register to read the e-books (about 2 minutes).', '')
    body = f'''<h1>{esc(lname(l))}の絵本<span class="o" lang="{l[2]}">{esc(l[5])}</span></h1>
<p style="margin-top:14px">{esc(l[3])}と日本語で読める、音声つきの電子絵本が {n}冊あります。どの本も、{esc(l[3])}だけ・やさしい日本語つき（ふりがなあり）・日本語つきから選べます。無料です。</p>
<p lang="{l[2]}">{esc(intro)}</p>
<p class="en">{n} free {esc(l[6])}–Japanese picture books with audio for children and families in Japan.</p>
<div class="cta"><a class="btn main" href="{up}?lang={l[1]}&amp;from=page">図書館に入る<small lang="{l[2]}">{esc(l[5])}</small></a><a class="btn" href="{up}?lang={l[1]}&amp;from=page&amp;register">はじめての方：無料の会員登録<small>約2分・アプリは不要</small></a></div>
<p lang="{l[2]}">{esc(reg)}</p>
{lists}<h2>ほかの ことばの本</h2>
{lang_links(langs, up, l[1])}'''
    ld = {'@type': 'CollectionPage', 'url': SITE + path, 'name': title, 'inLanguage': ['ja', l[2]], 'isAccessibleForFree': True,
          'mainEntity': {'@type': 'ItemList', 'numberOfItems': n, 'itemListElement': [
              {'@type': 'ListItem', 'position': i + 1, 'url': SITE + 'books/%s/' % b['id'], 'name': b['title']} for i, b in enumerate(books)]}}
    return path, page(path, title, desc, body, [('OurDAISY', ''), ('本の一覧', 'books/'), (l[3], path)], [ld], books[0]['img'])


def index_page(books, langs):
    up, path, n, k = '../', 'books/', len(books), len(langs)
    title = '無料の多言語絵本 %d冊・%d言語の一覧｜母語と日本語・音声つき OurDAISY' % (n, k)
    desc = '%sなど%d言語の絵本 %d冊を、母語とやさしい日本語・日本語で無料で読めます。外国につながる子どもの母語・日本語の学び、読み聞かせに使える音声つきの電子図書館です。' % ('・'.join(l[3] for l, _ in langs[:5]), k, n)
    new = sorted(books, key=lambda b: (b['added'], b['id']), reverse=True)[:12]
    body = f'''<h1>無料で読める多言語の絵本（{n}冊・{k}言語）</h1>
<p style="margin-top:14px">日本でくらす外国ルーツの子ども（外国につながる子ども）と家族のための、音声つきの電子絵本です。母語だけでも、やさしい日本語や日本語といっしょにでも読めます。声に合わせて文が光ります。</p>
<p class="en">Free multilingual picture books with audio, in {k} languages with Japanese.</p>
<h2>ことばから選ぶ</h2>
{lang_links(langs, up)}
<h2>あたらしい本</h2>
<ul class="list">{''.join(card(b, up, True) for b in new)}</ul>
<h2>学校・日本語教室・図書館の方へ</h2>
<ul class="dots"><li>日本語指導の教室や母語教室で、画面に映してみんなで読めます。母語の音声があるので、その言語がわからない先生も読み聞かせに使えます。</li><li>子ども一人ひとりのメール登録がいらない「クラスID」があります。ボランティアの教室は無料です。対象や申し込みは、図書館のメニュー「学校・自治体・図書館・企業などの方へ」をご覧ください。</li></ul>
<div class="cta"><a class="btn main" href="{up}?from=page">図書館に入る</a><a class="btn" href="{up}?from=page&amp;register">はじめての方：無料の会員登録<small>約2分・アプリは不要</small></a></div>'''
    ld = {'@type': 'CollectionPage', 'url': SITE + path, 'name': title, 'inLanguage': 'ja', 'isAccessibleForFree': True}
    return path, page(path, title, desc, body, [('OurDAISY', ''), ('本の一覧', path)], [ld])


def main():
    args = sys.argv[1:]
    state = json.loads(STATE.read_text(encoding='utf-8')) if STATE.exists() else {}
    books = parse(load_tsv(args[args.index('--tsv') + 1] if '--tsv' in args else ''))
    before = state.get('count', 0)
    if not books or (len(books) < before * (1 - MAX_DROP) and '--force' not in args):
        sys.exit('本の数が %d → %d 冊。一覧の読みそこないの心配があるので、何も変えずに止めました' % (before, len(books)))
    OUT.mkdir(exist_ok=True)
    covers(books, state)

    now = dt.datetime.now(JST)
    videos = json.loads((ROOT / 'tools' / 'book_videos.json').read_text(encoding='utf-8'))
    video = {k: v['url'] for k, v in videos.items() if dt.datetime.fromisoformat(v['from']) <= now}
    top = (ROOT / 'index.html').read_text(encoding='utf-8')
    langs, pages = [], []
    for l in LANGS:
        n = sum(b['lang'] is l for b in books)
        if n:
            langs.append((l, n))
    for l, _ in langs:
        f = ROOT / 'i18n' / (l[1] + '.json')
        words = json.loads(f.read_text(encoding='utf-8'))['t'] if f.exists() else {}
        m = re.search(r'<li lang="%s"><b>[^<]*</b>([^<]+)</li>' % l[2], top)      # トップの「それぞれの ことばで せつめい」の文
        mine = [b for b in books if b['lang'] is l]
        pages.append(lang_page(l, mine, langs, html.unescape(m.group(1)) if m else '', words))
        for i, b in enumerate(mine):       # 「ほかの本」は次の4冊（どの本にも、同じ数だけ入口ができる）
            same = [mine[(i + j) % len(mine)] for j in range(1, min(5, len(mine)))]
            pages.append(book_page(b, same, words, video.get(b['id'])))
    pages.insert(0, index_page(books, langs))

    (OUT / 'style.css').write_text(CSS + '\n', encoding='utf-8')
    old, new, changed, today = state.get('pages', {}), {}, [], now.date().isoformat()
    for path, text in pages:
        f = ROOT / path / 'index.html'
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding='utf-8')
        h = hashlib.sha256(text.encode()).hexdigest()[:16]
        same_as_before = old.get(path, {}).get('h') == h
        new[path] = {'h': h, 'd': old[path]['d'] if same_as_before else today}
        if not same_as_before:
            changed.append(SITE + path)
    for path in set(old) - set(new):       # 一覧から外れた本・言語
        shutil.rmtree(ROOT / path, ignore_errors=True)
        changed.append(SITE + path)
    rows = ['  <url><loc>%s</loc></url>' % SITE] + ['  <url><loc>%s%s</loc><lastmod>%s</lastmod></url>' % (SITE, p, new[p]['d']) for p, _ in pages]
    (ROOT / 'sitemap.xml').write_text('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n%s\n</urlset>\n' % '\n'.join(rows), encoding='utf-8')
    state.update(count=len(books), pages=new)
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=0, sort_keys=True) + '\n', encoding='utf-8')
    if os.environ.get('CHANGED_FILE'):
        Path(os.environ['CHANGED_FILE']).write_text('\n'.join(changed), encoding='utf-8')
    print('%d冊・%d言語・%dページ（変わったページ %d）' % (len(books), len(langs), len(pages), len(changed)))


if __name__ == '__main__':
    main()
