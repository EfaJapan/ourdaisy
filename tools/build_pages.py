#!/usr/bin/env python3
"""図書館の「本のページ」をつくる（検索サイトから来てもらうための、登録なしで見られる静的なページ）

  python3 tools/build_pages.py [--tsv 一覧のファイル] [--force]

つくるもの
  books/index.html            本の一覧の入口（ことばを えらぶ・あたらしい本）
  books/<言語>/index.html     言語ごとの本の一覧（ne・vi など。本が1冊もない言語はつくらない）
  books/BOOK-xxx/index.html   1冊ごとのページ
  books/img/BOOK-xxx.jpg      表紙（一覧の画像を小さくしたもの）
  sitemap.xml                 サイト地図（中身が変わったページだけ lastmod が新しくなる）
  tools/pages_state.json      前回の中身の控え（変わったページを見分けるため）

読むもの
  tools/book_easy.tsv         題（ふりがなつき）と、やさしい日本語の紹介。「漢字(かんじ)」と書く。
                              本が増えたら1行足す（番号・題・紹介をタブで区切る）。無い本は、一覧の題と紹介をそのまま出す
  tools/book_videos.json      動画（YouTube）のある本
  tools/trial_books.json      登録なしで読める「おためし」の本（番号）。図書館GAS の library_share.gs の一覧（LTR_BOOKS_ か CONFIG の TRY_BOOKS）とそろえる
                              books/try.json にして、図書館のトップと本のページで使う

画面の決まり（図書館のトップと同じ）：やさしい日本語（ふりがなつき）＋英語をならべて書く。英語は i18n/od-i18n.js が、
えらんだ ことばに入れ替える。だから T() の英語は i18n/*.json にある文と一字一句同じにする（無い文は、そこに13言語ぶん足す）。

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
AGES = {'A1': ('小学校(しょうがっこう)に 入(はい)る前(まえ)', '3-5', 'Preschool', '🐣'), 'A2': ('小学(しょうがく)1・2年生(ねんせい)', '6-8', 'Grades 1-2', '🌱'),
        'A3': ('小学(しょうがく)3・4年生(ねんせい)', '8-10', 'Grades 3-4', '🌷'), 'A4': ('小学(しょうがく)5・6年生(ねんせい)', '10-12', 'Grades 5-6', '🌳'),
        'A5': ('中学生(ちゅうがくせい)から', '12-', 'Junior High+', '🚀'), 'A6': ('だれでも', '', 'All Ages', '🌈')}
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
:root{--efa-blue:#0065A4;--efa-dark:#004070;--efa-light:#E6F2FA;--efa-accent:#F39800;--cream:#F7FBFF;--text:#1A2E45;--text-lt:#546E7A;--border:#B8D9F0;--shadow:0 2px 10px rgba(0,64,112,.09);--shadow-lg:0 6px 28px rgba(0,64,112,.14)}
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:"M PLUS Rounded 1c","Nunito","Hiragino Maru Gothic ProN","BIZ UDPGothic",Meiryo,sans-serif;background:var(--cream);color:var(--text);line-height:1.9;font-size:17px;word-break:keep-all;overflow-wrap:break-word}
a{color:var(--efa-blue)}img{max-width:100%}
a:focus-visible,summary:focus-visible{outline:4px solid var(--efa-accent);outline-offset:3px}
ruby{ruby-align:center}rt{font-size:.52em;color:var(--efa-blue);font-weight:700}
.en{display:block;font-family:"OD I18N","Nunito",sans-serif;font-size:.8em;color:var(--text-lt);font-weight:400;line-height:1.6;word-break:normal}
.adult,[data-od-skip] [lang],[data-od-skip][lang]{word-break:normal}
.site-header{background:var(--efa-dark);padding:10px 16px;display:flex;align-items:center;justify-content:space-between;gap:10px;position:sticky;top:0;z-index:300;box-shadow:0 2px 14px rgba(0,0,0,.28)}
.header-brand{display:flex;align-items:center;gap:10px;text-decoration:none;min-height:44px}
.header-brand img{height:40px;width:40px}
.header-brand b{display:block;font-size:14px;line-height:1.3;color:var(--efa-accent);font-weight:800}
.header-brand span span{display:block;font:400 11px/1.3 "Nunito",sans-serif;color:rgba(255,255,255,.8)}
.header-controls{flex:none}
.site-header .header-controls .od-lang-btn{min-height:44px;font-size:14px}.site-header .od-lang-btn .od-lang-name{display:inline}
.hero{background:linear-gradient(160deg,var(--efa-dark),var(--efa-blue));color:#fff;text-align:center;padding:30px 18px 0;position:relative;overflow:hidden}
.hero::before,.hero::after{content:"";position:absolute;border-radius:50%}
.hero::before{top:-60px;right:-60px;width:260px;height:260px;background:rgba(255,255,255,.06)}
.hero::after{bottom:30px;left:-40px;width:160px;height:160px;background:rgba(243,152,0,.14)}
.hero>*{position:relative;z-index:1}
.hero rt{color:#CFE8F8}.hero .en{color:rgba(255,255,255,.88)}
.badge{display:inline-block;background:var(--efa-accent);color:#fff;font:800 13px/1.6 "Nunito",sans-serif;letter-spacing:.06em;padding:4px 16px;border-radius:20px;box-shadow:0 3px 10px rgba(243,152,0,.4);margin-bottom:14px}
.hero h1{font-family:"Kaisei Decol","M PLUS Rounded 1c",serif;font-size:clamp(29px,7.6vw,52px);line-height:1.55;text-shadow:0 2px 10px rgba(0,0,0,.3)}
.hero h1 em{font-style:normal;color:#FFB83D}.hero h1 .od-add{display:block;font-family:"OD I18N","Nunito",sans-serif;font-size:.5em}
.hero .lead{font-weight:700;margin:8px auto 20px;max-width:680px;text-wrap:balance}
.hero .native{font-family:inherit;font-size:clamp(34px,9vw,58px);font-weight:800;line-height:1.6;display:block}
.illust{display:block;width:100%;max-width:760px;height:auto;margin:0 auto;border-radius:20px 20px 0 0;box-shadow:0 -4px 32px rgba(0,0,0,.25)}
.wave{display:block;width:calc(100% + 36px);margin:-2px -18px -1px;height:34px;max-width:none}
.fan{display:flex;justify-content:center;align-items:flex-end;height:150px;margin-top:4px}
.fan img{width:104px;height:130px;object-fit:cover;object-position:top;border-radius:12px;border:4px solid #fff;box-shadow:0 6px 18px rgba(0,0,0,.3);margin:0 -7px}
.fan img:nth-child(odd){transform:rotate(-5deg)}.fan img:nth-child(even){transform:rotate(4deg) translateY(-8px)}
main{max-width:1000px;margin:0 auto;padding:18px 16px 56px}
.crumb{font-size:14px;line-height:2;margin-bottom:12px}.crumb a{display:inline-block;padding:4px 0}
h2{font-size:clamp(21px,5vw,27px);font-weight:800;color:var(--efa-dark);line-height:1.6;text-align:center;margin:44px 0 18px}
h2 .en{font-size:.58em}
.tiles{list-style:none;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}
.tiles a{display:flex;flex-direction:column;align-items:center;height:100%;background:#fff;border:3px solid var(--border);border-radius:24px;padding:14px 8px 12px;text-decoration:none;color:var(--text);text-align:center;box-shadow:var(--shadow);transition:transform .15s,border-color .15s}
.tiles a:hover,.list a:hover{transform:translateY(-4px);border-color:var(--efa-accent)}
.tiles .pics{display:flex;justify-content:center;height:84px;margin-bottom:6px}
.tiles .pics img{width:62px;height:78px;object-fit:cover;object-position:top;border-radius:8px;border:3px solid #fff;box-shadow:0 2px 8px rgba(0,64,112,.25);margin:0 -7px}
.tiles .pics img:first-child{transform:rotate(-6deg)}.tiles .pics img:last-child{transform:rotate(6deg)}.tiles .pics img:nth-child(2){z-index:1}
.tiles b{font-size:clamp(17px,4.8vw,22px);line-height:1.7;color:var(--efa-dark)}.tiles span{font-size:14px;line-height:1.8;color:var(--text-lt)}
.tiles i{font-style:normal;font-weight:800;font-size:13px;background:#FFF3DC;color:#8A4B00;border-radius:14px;padding:3px 12px;margin-top:auto}
.list{list-style:none;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}
.list a{display:flex;flex-direction:column;height:100%;background:#fff;border:3px solid transparent;border-radius:20px;overflow:hidden;box-shadow:var(--shadow);text-decoration:none;color:var(--text);transition:transform .15s,border-color .15s}
.list img{display:block;width:100%;height:auto;aspect-ratio:4/5;object-fit:contain;background:#fff}
.list b{display:block;font-size:16px;line-height:1.75;padding:8px 12px 0;color:var(--efa-dark)}
.list span{display:block;font-size:14px;line-height:1.7;color:var(--text-lt);padding:2px 12px 8px}
.list i{align-self:flex-start;font-style:normal;font-weight:700;font-size:12px;line-height:1.9;background:var(--efa-light);color:var(--efa-dark);border-radius:12px;padding:3px 10px;margin:auto 12px 12px;max-width:calc(100% - 24px)}
.list i.try{background:#FFE2A8;color:#5A3200;margin-bottom:6px}.list i.try+i{margin-top:0}
.trynote{text-align:center;font-weight:800;color:#8A4B00}.vers a{display:block;margin:-12px -18px;padding:12px 18px;text-decoration:none;color:inherit}.vers li:has(a:hover){border-color:var(--efa-accent)}
.cta{display:flex;flex-wrap:wrap;gap:14px;justify-content:center;margin:26px 0 10px}
.btn{display:flex;flex-direction:column;justify-content:center;align-items:center;min-height:68px;border-radius:24px;padding:10px 28px;font-weight:800;font-size:19px;line-height:1.7;text-align:center;text-decoration:none;border:3px solid var(--efa-blue);color:var(--efa-blue);background:#fff;box-shadow:var(--shadow)}
.btn .en{font-size:.72em;color:inherit}
.btn.main{background:var(--efa-accent);border-color:var(--efa-accent);color:#3A2000;font-size:23px;box-shadow:0 6px 18px rgba(243,152,0,.4)}
.btn.main rt{color:#3A2000}
.btn:hover{filter:brightness(1.04);transform:translateY(-2px)}
.points{list-style:none;display:grid;gap:14px}
.points li{background:#fff;border-radius:24px;padding:16px 18px;box-shadow:var(--shadow);display:grid;grid-template-columns:58px minmax(0,1fr);gap:0 14px;align-items:center;font-weight:700}
.points .ic{font-size:40px;line-height:1.2;text-align:center}
.sheet{background:#fff;border-radius:28px;box-shadow:var(--shadow-lg);padding:20px 18px 22px}
.cover{display:block;width:100%;max-width:250px;height:auto;margin:0 auto 16px;border-radius:18px;box-shadow:var(--shadow-lg)}
.sheet h1{font-size:clamp(25px,6.4vw,36px);line-height:1.7;color:var(--efa-dark);text-align:center}
.sheet h1 span{display:block}.sheet h1 .j{font-size:.72em;color:var(--efa-blue)}
.tags{list-style:none;display:flex;flex-wrap:wrap;gap:8px;justify-content:center;margin:12px 0 14px}
.tags li{background:var(--efa-light);color:var(--efa-dark);border-radius:18px;padding:3px 14px;font-size:14px;font-weight:700}
.tags .en{display:inline;font-size:.86em;margin-left:.4em}
.intro{font-size:19px;line-height:2.1;font-weight:700}
.sheet .btn{width:100%}
.open{position:relative;background:#FFF9EC;border:3px solid #FFD98E;border-radius:24px;padding:16px 20px;font-size:20px;line-height:2}
.vers{list-style:none;display:grid;gap:12px}
.vers li{background:#fff;border:3px solid var(--border);border-radius:20px;padding:12px 18px;font-weight:700}
.adult{background:#fff;border:2px solid var(--border);border-radius:20px;padding:4px 18px;margin-top:44px;font-size:15px}
.adult summary{cursor:pointer;font-weight:700;color:var(--efa-dark);padding:12px 0;min-height:44px}.adult summary .en{display:inline;margin-left:.5em}
.adult p,.adult dl,.adult ul{margin-bottom:14px}.adult ul{padding-left:1.4em}
.adult dl{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:4px 16px}.adult dt{color:var(--text-lt)}
.more{text-align:center;margin-top:22px;font-weight:700}
footer{background:var(--efa-dark);color:#fff;padding:26px 18px 30px;font-size:14px;text-align:center}footer a{color:#fff;display:inline-block;padding:6px 8px}footer rt{color:#CFE8F8}
.doc{max-width:760px;margin:0 auto;font-size:17px;line-height:2;word-break:normal;line-break:strict}
.doc h2{text-align:left;margin:46px 0 14px;padding-left:14px;border-left:7px solid var(--efa-accent);font-size:clamp(20px,4.8vw,25px)}
.doc h3{font-size:18px;color:var(--efa-dark);margin:22px 0 4px}.doc p{margin-bottom:14px}
.doc ul:not(.list):not(.tiles){padding-left:1.4em;margin-bottom:14px}.doc li{margin-bottom:6px}
.doc .short{background:#FFF9EC;border:3px solid #FFD98E;border-radius:20px;padding:14px 20px;font-weight:700}.doc .short b{color:#8A4B00}
.doc .steps{list-style:none;counter-reset:s;padding:0}.doc .steps>li{counter-increment:s;position:relative;background:#fff;border-radius:20px;box-shadow:var(--shadow);padding:14px 18px 14px 66px;margin-bottom:12px}
.doc .steps>li::before{content:counter(s);position:absolute;left:16px;top:16px;width:36px;height:36px;border-radius:50%;background:var(--efa-blue);color:#fff;font:800 19px/36px "Nunito",sans-serif;text-align:center}
.doc .steps b{display:block;color:var(--efa-dark);font-size:18px}
.doc table{width:100%;border-collapse:separate;border-spacing:0;background:#fff;border:2px solid var(--border);border-radius:16px;overflow:hidden;margin-bottom:16px;font-size:16px;line-height:1.8}
.doc th,.doc td{padding:10px 14px;text-align:left;vertical-align:top;border-top:1px solid var(--border)}.doc tr:first-child>*{border-top:0}
.doc th{background:var(--efa-light);color:var(--efa-dark);width:32%}
.doc .say{background:#fff;border-radius:16px;box-shadow:var(--shadow);padding:12px 18px 12px 34px!important}
.doc .half th{width:50%}
.doc .fees{list-style:none;padding:0!important;display:grid;gap:12px}.doc .fees li{background:#fff;border-radius:18px;box-shadow:var(--shadow);border-left:9px solid var(--efa-accent);padding:14px 18px;margin:0}.doc .fees li.free{border-color:#2E9D5B}
.doc .fees b{font-size:18px;color:var(--efa-dark)}.doc .fees span{display:block}.doc .fees .tag,.doc td .free,.doc td .paid{display:inline-block;font-size:15px;line-height:1.7;border-radius:10px;padding:0 12px;margin-right:10px;background:#FFE2A8;color:#5A3200}.doc .fees .free .tag,.doc td .free{background:#2E7D4F;color:#fff}
.doc .src{font-size:14px;color:var(--text-lt)}.doc .list,.doc .tiles{margin:14px 0}
.doc .next{display:grid;gap:14px;margin:18px 0}.doc .next a{display:block;background:#fff;border:3px solid var(--border);border-radius:20px;padding:14px 20px;text-decoration:none;color:var(--text)}.doc .next a:hover{border-color:var(--efa-accent)}.doc .next b{display:block;color:var(--efa-blue);font-size:19px}
.hero.plain{padding-top:24px}.hero.plain h1{font-size:clamp(26px,6.4vw,42px);text-wrap:balance}.hero.plain .illust{max-width:560px}.hero.plain .lead{font-weight:400;word-break:normal}
@media(min-width:680px){
.tiles{grid-template-columns:repeat(4,minmax(0,1fr))}.list{grid-template-columns:repeat(4,minmax(0,1fr));gap:20px}
.points,.vers{grid-template-columns:repeat(2,minmax(0,1fr))}.vers.v3{grid-template-columns:repeat(3,minmax(0,1fr))}
.sheet{display:grid;grid-template-columns:290px minmax(0,1fr);gap:34px;padding:32px;align-items:start}.cover{max-width:none;margin:0}
.sheet h1{text-align:left}.tags{justify-content:flex-start}.fan{height:180px}.fan img{width:128px;height:160px}.wave{height:60px}
}
@media(prefers-reduced-motion:reduce){*{transition:none!important}}
'''.strip()


RB = re.compile(r'([一-龯々]+)\(([ぁ-んー]+)\)')


def ruby(s):
    """「漢字(かんじ)」を、ふりがなつきの HTML にする"""
    return RB.sub(r'<ruby>\1<rt>\2</rt></ruby>', esc(s))


def plain(s):
    return RB.sub(r'\1', s)


def T(ja, en, tag='span'):
    """やさしい日本語＋英語（英語は od-i18n.js が、えらんだ ことばに入れ替える）"""
    return '<%s class="ja">%s</%s><span class="en">%s</span>' % (tag, ruby(ja), tag, html.escape(en, quote=False))


WAVE = '<svg class="wave" viewBox="0 0 1200 60" preserveAspectRatio="none" aria-hidden="true"><path d="M0 60V30C200 0 400 0 600 24S1000 56 1200 20V60Z" fill="#F7FBFF"/></svg>'
FREE = 'This library is completely free. No payment needed!'
LIGHT = 'Text lights up as it is read. Change speed and colors.'
NOAPP = 'No app needed. Just tap “▶ Read” on your phone or tablet.'
BOTH = 'Reading in both languages helps children keep their family language while learning Japanese.'
VERS = {'MT': ('👂', '%sだけ', 'Mother tongue only'), 'EJ': ('🌱', '%s ＋ やさしい 日本語(にほんご)', '+ Easy Japanese'), 'SJ': ('📖', '%s ＋ 日本語(にほんご)', '+ Japanese')}


def page(path, title, desc, body, crumbs, ld, image='', hero='', lang='', i18n=True):
    """crumbs: [(名前, 図書館の頭からの道)]。最後が今のページ。lang: その本のことば（日本語の端末では、はじめにこのことばをならべる）。i18n：ことばの切り替えを出すか（おとな向けの日本語だけのページでは出さない）"""
    up = '../' * path.count('/')
    url = SITE + path
    img = SITE + (image or 'icons/og-image.jpg')
    bc = {'@type': 'BreadcrumbList', 'itemListElement': [
        {'@type': 'ListItem', 'position': i + 1, 'name': plain(n), 'item': SITE + p} for i, (n, p) in enumerate(crumbs)]}
    data = json.dumps({'@context': 'https://schema.org', '@graph': ld + [bc]}, ensure_ascii=False).replace('<', '\\u003c')
    nav = ' › '.join('<span aria-current="page">%s</span>' % ruby(n) if i == len(crumbs) - 1 else '<a href="%s">%s%s</a>' % (up + p, '' if i else '🏠 ', ruby(n))
                     for i, (n, p) in enumerate(crumbs))
    return f'''<!DOCTYPE html>
<html lang="ja"{' data-od-page="%s"' % lang if lang else ''}>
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
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=M+PLUS+Rounded+1c:wght@400;700;800&amp;family=Nunito:wght@400;700;800&amp;family=Kaisei+Decol:wght@700&amp;display=swap">
<link rel="stylesheet" href="{up}books/style.css?v={CSS_V}">
<script type="application/ld+json">{data}</script>
{f'<script src="{up}i18n/od-i18n.js?v=1_3_1" defer></script>' if i18n else ''}
<script src="{up}ads/tag.js?v=1" defer></script>
</head>
<body>
<header class="site-header"><a class="header-brand" href="{up}"><img src="{up}icons/efa-logo.png" width="40" height="40" alt="エファジャパン"><span data-od-skip><b>EFA OURDAISY</b><span>Multimedia Daisy Library</span></span></a>{'<div class="header-controls"></div>' if i18n else ''}</header>
{hero}<main>
<nav class="crumb" aria-label="いまの場所" data-od-skip>{nav}</nav>
{body}
</main>
<footer><p><a href="{up}">{ruby('図書館(としょかん)の トップ')}</a><a href="{up}books/">{ruby('本(ほん)を さがす')}</a><a href="{up}books/guide/">{ruby('先生(せんせい)・支援(しえん)する方(かた)へ')}</a><a href="https://efajapan.github.io/ourdaisy-studio/">{ruby('本(ほん)づくりの ボランティア')}</a></p><p data-od-skip>運営：<a href="https://www.efa-japan.org/">認定NPO法人エファジャパン</a></p><p data-od-skip><small>Google の広告から来た方の「登録」「本を開いた」の数だけを、Google の Cookie で数えています。名前やメールアドレスは送りません。<br>If you came from a Google ad, we use a Google cookie only to count sign-ups and book openings. We never send your name or email.</small></p></footer>
</body>
</html>
'''


CSS_V = hashlib.sha256(CSS.encode()).hexdigest()[:8]


def cut(s, n):
    return s if len(s) <= n else s[:n - 1].rstrip('、。 ') + '…'


def lname(l):
    return l[3] + ('（%s）' % l[4] if l[4] else '')


def lruby(l):
    """ことばの名前（ふりがなつきの書き方）"""
    return '中国語(ちゅうごくご)' if l[1] == 'zh' else l[3].replace('語', '語(ご)')


def pic(b, up, alt=''):
    return '<img loading="lazy" src="%s" alt="%s" width="%d" height="%d">' % (up + b['img'], esc(alt), b['w'], b['h']) if b['img'] else ''


def card(b, up, show_lang=False):
    free = '<i class="try">🎁 とうろくなし</i>' if b['trial'] else ''
    tag = free + '<i>%s</i>' % (ruby(lruby(b['lang'])) if show_lang else ruby('%s %s' % (b['age'][3], b['age'][0]))) if show_lang or b['age'] else free
    return '<li><a href="%sbooks/%s/" data-od-skip>%s<b>%s</b><span lang="%s">%s</span>%s</a></li>' % (
        up, b['id'], pic(b, up), ruby(b['jpr']), b['lang'][2], esc(b['title']), tag)


def enter(up, q):
    """図書館への入口のボタン2つ"""
    return f'''<div class="cta"><a class="btn main" href="{up}?{q}from=page">{T('🚀 図書館(としょかん)に 入(はい)る', 'Log in to the library')}</a><a class="btn" href="{up}?{q}from=page&amp;register">{T('✏️ はじめての人(ひと)は とうろく', 'Register here')}</a></div>'''


def points(*rows):
    return '<ul class="points">%s</ul>' % ''.join('<li><span class="ic" aria-hidden="true">%s</span><div>%s</div></li>' % (i, T(j, e)) for i, j, e in rows)


P_LIGHT = ('✨', '声(こえ)に あわせて、文字(もじ)が 光(ひか)ります。', LIGHT)
P_BOTH = ('💬', '家族(かぞく)の ことばと 日本語(にほんご)。両方(りょうほう)で 読(よ)めます。', BOTH)
P_FREE = ('🎁', 'お金(かね)は いりません。ぜんぶ 無料(むりょう)です。', FREE)
P_APP = ('📱', 'アプリは いりません。スマホや タブレットで 読(よ)めます。', NOAPP)


def book_page(b, same, video):
    l = b['lang']
    up = '../../'
    path = 'books/%s/' % b['id']
    opens = next(v for v in ('EJ', 'SJ', 'MT') if v in b['vers'])
    read = '%s?book=%s-%s&amp;from=page' % (up, b['id'], opens)
    names = '%s（%s）' % (b['jp'], b['title']) if b['jp'] != b['title'] else b['jp']
    title = '%s｜%sの%s・日本語つき・音声つき・無料 OurDAISY' % (names, l[3], b['kind'])
    desc = cut(b['desc'], 80) + '%sとやさしい日本語・日本語で読める、音声つきの無料の電子%s。' % (l[3], '絵本' if b['kind'] == '絵本' else '図書')
    tags = '<li>🌏 %s</li>' % ruby(lruby(l))
    if b['age']:
        tags += '<li>%s %s</li>' % (b['age'][3], T(b['age'][0], b['age'][2]))
    if b['pages']:
        tags += '<li>📄 %sページ</li>' % b['pages']
    credit = ''.join('<dt>%s</dt><dd>%s</dd>' % (k, esc(v)) for k, v in (('文', b['author']), ('絵', b['illust']), ('出版', b['pub'])) if v)
    img = '<img class="cover" src="%s" width="%d" height="%d" alt="%s">' % (up + b['img'], b['w'], b['h'], esc('『%s』の表紙' % b['jp'])) if b['img'] else ''
    vid = '<a class="btn" href="%s" rel="noopener">%s</a>' % (esc(video), T('🎬 動画(どうが)で 聞(き)く', 'Listen on YouTube')) if video else ''
    need = ('この本は、登録なしで読めます。Free %s–Japanese digital book with audio. No registration needed.' if b['trial'] else
            '読むには無料の会員登録（約2分）が必要です。Free %s–Japanese digital book with audio. Free registration is required to read.') % esc(l[6])
    main_btn = '<a class="btn main" data-ad-open href="%s">%%s</a>' % read
    if b['trial']:      # おためし：登録なしで、すぐ開く
        cta = main_btn % T('▶ とうろく なしで 読(よ)む', 'Read without registering')
        cta += '<a class="btn" href="%s?from=page&amp;register">%s</a>' % (up, T('✏️ とうろくして もっと 読(よ)む', 'Register for free to read more books'))
    else:
        cta = main_btn % T('▶ この本(ほん)を 読(よ)む', 'Read') + '<a class="btn" href="%s&amp;register">%s</a>' % (read, T('✏️ はじめての人(ひと)は とうろく', 'Register here'))
    ver = lambda v: T(VERS[v][0] + ' ' + VERS[v][1] % lruby(l), VERS[v][2])
    if b['trial']:
        vers = ''.join('<li><a href="%s?book=%s-%s&amp;from=page">%s</a></li>' % (up, b['id'], v, ver(v)) for v in b['vers'])
    else:
        vers = ''.join('<li>%s</li>' % ver(v) for v in b['vers'])
    intro = '<p class="intro" data-od-skip>%s</p>' % ruby(b['easy']) if b['easy'] else '<p data-od-skip>%s</p>' % esc(b['desc'])
    body = f'''<article>
<div class="sheet">
<div>{img}</div>
<div>
<h1 data-od-skip><span class="o" lang="{l[2]}">{esc(b['title'])}</span><span class="j">{ruby(b['jpr'])}</span></h1>
<ul class="tags">{tags}</ul>
{intro}
<div class="cta">{cta}{vid}</div>
</div>
</div>
''' + (f'''<h2>{T('📖 お話(はなし)の はじまり', 'How the story begins')}</h2>
<p class="open" lang="{l[2]}" data-od-skip>{esc(b['opening'])}</p>
''' if b['opening'] else '') + f'''<h2>{T('👀 読(よ)みかたを えらべます', 'Each book comes in three versions: mother tongue only, mother tongue + easy Japanese, and mother tongue + Japanese.' if len(b['vers']) == 3 else 'Read together as a family')}</h2>
<ul class="vers v{len(b['vers'])}">{vers}</ul>
<h2>{T('🎧 この図書館(としょかん)の いいところ', 'About OurDAISY')}</h2>
{points(P_LIGHT, P_BOTH, P_FREE, P_APP)}
''' + (f'''<h2>{T('📚 ' + lruby(l) + 'の ほかの本(ほん)', 'More books')}</h2>
<ul class="list">{''.join(card(x, up) for x in same)}</ul>
''' if same else '') + f'''<div class="cta"><a class="btn" href="{up}books/{l[1]}/">{T(lruby(l) + 'の 本(ほん)を ぜんぶ 見(み)る', 'See all books')}</a></div>
<details class="adult"><summary>{T('おとなの方(かた)へ：この本(ほん)について', 'About this book')}</summary>
<div data-od-skip><p>{esc(b['desc'])}</p>
<dl><dt>ことば</dt><dd>{esc(lname(l))}・日本語</dd>{credit}<dt>日本語訳・音声</dt><dd>エファジャパン（声は合成音声）</dd></dl>
<p>{need}</p></div></details>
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
    return path, page(path, title, desc, body, [('図書館(としょかん)', ''), ('本(ほん)を さがす', 'books/'), (lruby(l), 'books/%s/' % l[1]), (b['jpr'], path)],
                      [ld], b['img'], lang=l[1])


def lang_tiles(langs, books, up, cur=''):
    out = ''
    for l, n in langs:
        if l[1] != cur:
            pics = ''.join(pic(b, up) for b in [b for b in books if b['lang'] is l and b['img']][-3:])
            out += '<li><a href="%sbooks/%s/" data-od-skip><span class="pics">%s</span><b lang="%s">%s</b><span>%s</span><i>%dさつ</i></a></li>' % (
                up, l[1], pics, l[2], esc(l[5]), ruby(lruby(l)), n)
    return '<ul class="tiles">%s</ul>' % out


def lang_page(l, books, langs, intro, allbooks):
    up, path, n = '../../', 'books/%s/' % l[1], len(books)
    title = '%sの絵本 %d冊｜日本語つき・音声つき・無料で読める OurDAISY（%s）' % (lname(l), n, l[5])
    desc = '%sの絵本を、やさしい日本語・日本語といっしょに無料で読めます。声に合わせて文が光る音声つきの電子絵本 %d冊。家庭、母語教室、日本語教室、学校の読み聞かせに。%s' % (lname(l), n, intro)
    groups = [(a, [b for b in books if b['age'] is a]) for a in AGES.values()]
    rest = [b for b in books if not b['age']]
    lists = ''.join('<h2>%s</h2>\n<ul class="list">%s</ul>\n' % (T('%s %s' % (a[3], a[0]), a[2]), ''.join(card(b, up) for b in bs)) for a, bs in groups if bs)
    if rest:
        lists += '<h2>%s</h2>\n<ul class="list">%s</ul>\n' % (T('📚 ほかの本(ほん)', 'More books'), ''.join(card(b, up) for b in rest))
    fan = ''.join(pic(b, up) for b in [b for b in books if b['img']][-4:])
    hero = f'''<section class="hero"><h1 data-od-skip><span class="native" lang="{l[2]}">{esc(l[5])}</span>{ruby(lruby(l))}の <em>{ruby('絵本(えほん)')} {n}さつ</em></h1>
<p class="lead" lang="{l[2]}" data-od-skip>{esc(intro)}</p>
<div class="fan" aria-hidden="true">{fan}</div>{WAVE}</section>
'''
    body = f'''{lists}<h2>{T('🚀 さあ、読(よ)もう！', 'Welcome! Please register to read the e-books (about 2 minutes).')}</h2>
{enter(up, 'lang=%s&amp;' % l[1])}
<h2>{T('🎧 この図書館(としょかん)の いいところ', 'About OurDAISY')}</h2>
{points(P_LIGHT, P_BOTH, P_FREE, P_APP)}
<h2>{T('🌏 ほかの ことばの 本(ほん)', 'More books')}</h2>
{lang_tiles(langs, allbooks, up, l[1])}
<details class="adult"><summary>{T('おとなの方(かた)へ', 'For parents, teachers and supporters')}</summary>
<div data-od-skip><p>{esc(lname(l))}と日本語で読める、音声つきの電子絵本が {n}冊あります。どの本も、{esc(l[3])}だけ・やさしい日本語つき（ふりがなあり）・日本語つきから選べます。個人での利用は無料です。家庭や教室での読み聞かせに使えます。<a href="{up}books/guide/yomikikase/">母語の読み聞かせのやり方</a></p>
<p>{n} free {esc(l[6])}–Japanese picture books with audio for children and families in Japan.</p></div></details>'''
    ld = {'@type': 'CollectionPage', 'url': SITE + path, 'name': title, 'inLanguage': ['ja', l[2]], 'isAccessibleForFree': True,
          'mainEntity': {'@type': 'ItemList', 'numberOfItems': n, 'itemListElement': [
              {'@type': 'ListItem', 'position': i + 1, 'url': SITE + 'books/%s/' % b['id'], 'name': b['title']} for i, b in enumerate(books)]}}
    return path, page(path, title, desc, body, [('図書館(としょかん)', ''), ('本(ほん)を さがす', 'books/'), (lruby(l), path)], [ld], books[0]['img'], hero, l[1])


def index_page(books, langs):
    up, path, n, k = '../', 'books/', len(books), len(langs)
    title = '無料の多言語絵本 %d冊・%d言語の一覧｜母語と日本語・音声つき OurDAISY' % (n, k)
    desc = '%sなど%d言語の絵本 %d冊を、母語とやさしい日本語・日本語で無料で読めます。外国につながる子どもの母語・日本語の学び、読み聞かせに使える音声つきの電子図書館です。' % ('・'.join(l[3] for l, _ in langs[:5]), k, n)
    new = sorted(books, key=lambda b: (b['added'], b['id']), reverse=True)[:12]
    hero = f'''<section class="hero"><div class="badge" data-od-skip>EFA OURDAISY</div>
<h1 data-od-skip>{ruby('世界(せかい)の 言葉(ことば)で')} <em>{ruby('読(よ)もう！')}</em></h1>
<div class="lead">{T('%dの ことば、%dさつの 絵本(えほん)。声(こえ)も 聞(き)けます。' % (k, n), 'Books available in many languages with Japanese versions.')}</div>
<img class="illust" src="{up}icons/hero.jpg" width="1200" height="685" alt="図書館で 本や タブレットを 読む 子どもたち">{WAVE}</section>
'''
    trial = ''.join(card(b, up, True) for b in sorted((b for b in books if b['trial']), key=lambda b: (b['n'], b['lang'][1])))
    body = f'''<h2>{T('🌏 どの ことばで 読(よ)む？', 'Which language do you want to read?')}</h2>
{lang_tiles(langs, books, up)}
<h2>{T('🎁 とうろく なしで 読(よ)める本(ほん)', 'Read without registering')}</h2>
<ul class="list">{trial}</ul>
<h2>{T('✨ あたらしい本(ほん)', 'New books')}</h2>
<ul class="list">{''.join(card(b, up, True) for b in new)}</ul>
<h2>{T('🎧 この図書館(としょかん)の いいところ', 'About OurDAISY')}</h2>
{points(P_LIGHT, P_BOTH, P_FREE, P_APP)}
<h2>{T('🚀 さあ、読(よ)もう！', 'Welcome! Please register to read the e-books (about 2 minutes).')}</h2>
{enter(up, '')}
<details class="adult" open><summary>{T('先生(せんせい)・支援(しえん)する方(かた)へ', 'For parents, teachers and supporters')}</summary>
<ul data-od-skip><li>日本でくらす外国ルーツの子ども（外国につながる子ども）と家族のための、音声つきの多言語の電子絵本です。</li><li>日本語指導の教室や母語教室で、画面に映してみんなで読めます。母語の音声があるので、その言語がわからない先生も読み聞かせに使えます。</li><li>子ども一人ひとりのメール登録がいらない「クラスID」があります。ボランティアで運営する教室は無料、学校などは有料（無料体験あり）です。<a href="{up}books/guide/kyoushitsu/#classid">無料と有料の分け方</a></li><li><a href="{up}books/guide/">先生・支援する方へのご案内</a>（<a href="{up}books/guide/yomikikase/">母語の読み聞かせのやり方</a>、<a href="{up}books/guide/kyoushitsu/">教室での使い方</a>）</li></ul></details>'''
    ld = {'@type': 'CollectionPage', 'url': SITE + path, 'name': title, 'inLanguage': 'ja', 'isAccessibleForFree': True}
    return path, page(path, title, desc, body, [('図書館(としょかん)', ''), ('本(ほん)を さがす', path)], [ld], hero=hero)


GUIDE = [('先生(せんせい)・支援(しえん)する方(かた)へ', 'books/guide/')]


def guide_page(path, title, desc, h1, lead, body, name, art, image=''):
    """先生・支援者向けの読みもの（おとな向けの日本語だけ。ことばの切り替えは出さない）"""
    hero = '<section class="hero plain"><h1>%s</h1><p class="lead">%s</p>%s%s</section>\n' % (h1, esc(lead), art, WAVE)
    crumbs = [('図書館(としょかん)', ''), ('本(ほん)を さがす', 'books/')] + GUIDE + ([(name, path)] if name else [])
    ld = {'@type': 'Article' if name else 'WebPage', 'url': SITE + path, 'headline' if name else 'name': title.split('｜')[0], 'description': desc, 'inLanguage': 'ja', 'isAccessibleForFree': True,
          'publisher': {'@type': 'NGO', 'name': '認定NPO法人エファジャパン', 'url': 'https://www.efa-japan.org/'}}
    if name:
        ld['author'] = ld['publisher']
    return path, page(path, title, desc, '<article class="doc">\n%s\n</article>' % body, crumbs, [ld], image, hero, i18n=False)


def guide_pages(books, langs):
    names = '・'.join(l[3] for l, _ in langs)
    one = {}                               # ためす本：ことばごとに1冊
    for b in books:
        if b['trial']:
            one.setdefault(b['lang'][1], b)
    up = '../../../'
    trial = '<ul class="list">%s</ul>' % ''.join(card(b, up, True) for b in one.values())
    fan = lambda bs: '<div class="fan" aria-hidden="true">%s</div>' % ''.join(pic(b, up) for b in bs)
    some = list(one.values())
    ill = '<img class="illust" src="../../icons/hero.jpg" width="1200" height="685" alt="図書館で 本や タブレットを 読む 子どもたち">'
    ask = '<a href="%s?org">学校・自治体・図書館・企業などの方へ</a>'
    yomi = ('<a href="%s"><b>母語の読み聞かせのやり方</b>その言語が話せなくてもできる、5つの手順と声のかけ方。</a>')
    room = ('<a href="%s"><b>日本語教室・国際教室での使い方</b>15分の進め方、場面ごとの使い方、無料と有料の分け方。</a>')

    # 無料・有料の分け方。料金や条件（GAS の CONFIG の ORG_～、index.html の団体利用のページ）を変えたら、ここも直す
    fees = '''<ul class="fees">
<li class="free"><b class="tag">無料</b><b>個人で読む</b><span>家族、子ども、先生、支援者。会員登録をするだけで、クラスIDはいりません。</span></li>
<li class="free"><b class="tag">無料</b><b>ボランティアで運営する教室・当事者団体</b><span>日本語教室、母語教室など。「クラスID」を1団体に1つ、無料でお渡しします。NPOの運営でも、行政からの受託事業や指定管理、事業収入で運営する教室は、有料になります。</span></li>
<li class="paid"><b class="tag">有料</b><b>学校・教育委員会</b><span>「クラスID」の年間契約です。1校で年30,000円（税込）、2校目からは割安になります。はじめに60日間、無料で試せます。体験のあと、自動で有料になることはありません。</span></li>
<li class="paid"><b class="tag">有料</b><b>公共図書館・自治体・国際交流協会・企業、受託事業・指定管理の運営団体（NPOも）など</b><span>使い方に合わせてご案内します。はじめにメールでご相談ください。</span></li>
</ul>
<p>「クラスID」は、子どもが名前もメールアドレスも入れずに読める、団体用の番号です。読めるのは、著作権の条件で団体での利用が認められている本です。</p>'''
    hub = f'''<p class="short">OurDAISY（アワデイジー）は、外国につながる子どもと家族が、<b>母語と日本語の両方で絵本を楽しめる、無料のオンライン図書館</b>です。認定NPO法人エファジャパンが運営しています。</p>
<div class="next">{yomi % 'yomikikase/'}{room % 'kyoushitsu/'}</div>
<h2>どんな図書館か</h2>
<table>
<tr><th>ことば</th><td>{names}（それぞれ日本語つき）</td></tr>
<tr><th>本</th><td>{len(books)}冊。小学校に入る前から低学年向けの絵本が中心です。<a href="../">本の一覧を見る</a></td></tr>
<tr><th>読み方</th><td>母語だけ、母語とやさしい日本語（ふりがなつき）、母語と日本語の3つから選べます。</td></tr>
<tr><th>音声</th><td>声に合わせて、読んでいる文の色が変わります。速さや、文字と背景の色も変えられます。声は合成音声です。</td></tr>
<tr><th>使うもの</th><td>スマートフォン、タブレット、パソコンのブラウザ。アプリはいりません。</td></tr>
<tr><th>料金</th><td>個人は無料です。団体は、運営のしかたで無料と有料に分かれます（下の「無料で使えるとき、有料のとき」）。</td></tr>
</table>
<h2>無料で使えるとき、有料のとき</h2>
{fees}
<p><a href="kyoushitsu/#classid">迷いやすい例を見る</a></p>
<h2>保護者や利用者に紹介するとき</h2>
<p>リンクを載せること、チラシやおたよりで紹介することは、いつでも無料です。連絡もいりません。ことばごとのページを、そのまま家族に渡せます。</p>
{lang_tiles(langs, books, '../../')}
<h2>リンク集などに載せるときの紹介文</h2>
<p>次の文は、そのままお使いいただけます。長さに合わせて直してもかまいません。</p>
<p class="open" style="font-size:17px">OurDAISY（認定NPO法人エファジャパン）　外国につながる子どもと家族のための、無料の多言語電子図書館。{names}の絵本を、母語と日本語、または母語とやさしい日本語で、音声を聞きながら読める。<br>https://ourdaisy.efa-japan.org/</p>
<h2>お問い合わせ</h2>
<p>学校・教育委員会・図書館・自治体などでのご利用は、{ask % '../../'}をご覧ください。ご質問は <a href="mailto:info@efa-japan.org">info@efa-japan.org</a> へどうぞ。</p>'''

    how = f'''<p class="short">その言語が話せなくても、母語の読み聞かせはできます。<b>母語は音声や家族の声に任せ、先生は同じページを日本語で読む</b>。これを1ページずつくり返すのが、いちばん始めやすい方法です。</p>
<h2>用意するもの</h2>
<ul><li>母語と日本語の両方がある絵本（1冊。はじめは10ページくらいの短いもの）</li><li>音声を流せるスマートフォンやタブレット。その言語を話す家族や通訳の方がいれば、その人の声がいちばんです</li><li>あれば、絵を大きく見せるための画面や、紙の本</li></ul>
<h2>手順</h2>
<ol class="steps">
<li><b>家庭で使っていることばを確かめる</b>国籍だけではわかりません。同じ国でも、家で話すことばがちがうことがあります。本人か家族に「おうちでは、何語で話しますか」とたずねます。</li>
<li><b>表紙と絵だけを、いっしょに見る</b>読む前に「これは何かな」「だれが出てくるかな」と話します。答えは、母語でも、日本語でも、指さしでもかまいません。</li>
<li><b>1ページを、母語で聞く</b>音声を流します。先生は口をはさまず、絵を指さしながら、いっしょに聞きます。</li>
<li><b>同じページを、日本語で読む</b>ゆっくり、短く区切って読みます。まだ日本語に慣れていない子には、やさしい日本語の文を使います。</li>
<li><b>最後に、ひとことだけ話す</b>「どのページが好き？」のように、答えやすいことを一つだけ聞きます。内容の確かめやテストにはしません。</li>
</ol>
<h2>子どもの様子に合わせた読み方</h2>
<table>
<tr><th>日本に来たばかり</th><td>まず母語だけで最後まで聞きます。話がわかってから、2回目に日本語をそえます。</td></tr>
<tr><th>日本語を習っているところ</th><td>1ページずつ、母語、やさしい日本語の順に読みます。</td></tr>
<tr><th>日本語のほうが得意</th><td>先に日本語で読み、あとから母語を聞きます。知っている単語が一つ見つかれば十分です。</td></tr>
<tr><th>いろいろなことばの子が集まる</th><td>日本語で1冊読み、好きなページだけを、それぞれのことばで聞きます。</td></tr>
</table>
<h2>声のかけ方の例</h2>
<ul class="say"><li>「○○さんのことばで、聞いてみよう」</li><li>「きれいな音だね。もう一回、聞いてもいい？」</li><li>「これは、おうちでは何て言うの？ 先生にも教えて」</li><li>「（家族に）おうちでも、おうちのことばで読んであげてください。日本語でなくて大丈夫です」</li></ul>
<h2>気をつけること</h2>
<ul><li><b>みんなの前で、急に母語を話させない。</b>注目されるのがつらい子もいます。前もって本人に聞き、いやなら、しません。</li><li><b>子どもを通訳にしない。</b>楽しむ時間が、仕事になってしまいます。</li><li><b>母語をいやがる日があってもよい。</b>「また今度ね」で終わりにします。</li><li><b>発音を直さない。</b>まちがいを気にせず、声に出せることを大切にします。</li><li><b>音声は、発音の手本ではありません。</b>OurDAISY の声は合成音声です。家族やその言語を話す人が読めるときは、ぜひその声で読んでください。</li></ul>
<h2>母語で読むことが、なぜ大切か</h2>
<p>母語は、家族と気持ちを伝え合うことばであり、自分のルーツを大切に思う土台です。愛知県の母語教育サポートブック「KOTOBA」でも、母語や母文化にふれて学ぶことは、自分らしさの確立や、親子のコミュニケーションのために大切だと説明されています。</p>
<p class="src">もっとくわしく：<a href="https://www.pref.aichi.jp/soshiki/tabunka/0000060441.html" rel="noopener">愛知県「母語教育サポートブック『KOTOBA』」</a>／<a href="https://www.mief.or.jp/jp/yomikikase/hajimetenotagengoyomikikase_handbook.pdf" rel="noopener">三重県国際交流財団「はじめての多言語読み聞かせハンドブック」（PDF）</a></p>
<h2>すぐに試せる絵本</h2>
<p>会員登録をしなくても読める絵本です。どれも母語と日本語の音声がついています。</p>
{trial}
<div class="next">{room % '../kyoushitsu/'}</div>'''

    use = f'''<p class="short">多言語の絵本は、日本語を教える教材としてだけでなく、<b>「自分のことばがわかってもらえる」と子どもが感じる時間</b>をつくるために使えます。1回15分から始められます。</p>
<h2>15分の進め方（取り出し指導・日本語教室）</h2>
<table>
<tr><th>はじめの2分</th><td>表紙を見て、何の話かを想像します。母語でも日本語でもかまいません。</td></tr>
<tr><th>5分</th><td>母語で、最後まで聞きます。先生も、いっしょに聞きます。</td></tr>
<tr><th>5分</th><td>同じ本を、やさしい日本語で聞きます。気に入った文で止めて、まねして言ってみます。</td></tr>
<tr><th>終わりの3分</th><td>覚えたい日本語を一つ選んで書きます。となりに、母語でも書きます。</td></tr>
</table>
<p>次の回も同じ本を使うと、日本語だけで読める所がふえていくのがわかります。毎回新しい本にしなくて大丈夫です。</p>
<h2>場面ごとの使い方</h2>
<h3>ボランティアの日本語教室</h3>
<p>年齢や日本語の力がばらばらでも、一人ずつ自分の端末で、自分のことばの本を読めます。来た子から始められるので、教室の始まりの10分に向いています。</p>
<h3>母語教室</h3>
<p>母語だけの版を使います。文を一つずつ聞けるので、あとについて読む練習ができます。声は合成音声なので、その言語を話す先生の声と合わせて使ってください。</p>
<h3>学級・朝読書・国際理解の学習</h3>
<p>友だちの家族のことばを、みんなで聞きます。だれのことばかを紹介したいときは、前もって本人と家族に確かめます。</p>
<h3>学校図書館・公共図書館</h3>
<p>外国語の絵本の棚に案内を置くと、所蔵していないことばの本も紹介できます。ことばごとのページを案内に使えます。</p>
<h2 id="classid">無料で使えるとき、有料のとき</h2>
{fees}
<h3>迷いやすい例</h3>
<table class="half">
<tr><th>学校の先生が、自分の会員登録で、子どもと読む</th><td><b class="free">無料</b>　個人の利用です。</td></tr>
<tr><th>学校の授業で、大きな画面に映してみんなで読む</th><td><b class="paid">有料</b>　学校のクラスIDを使います。はじめに無料体験ができます。</td></tr>
<tr><th>学校や図書館が、保護者や利用者にサイトを紹介する</th><td><b class="free">無料</b>　読む人は、それぞれ個人で登録します。</td></tr>
<tr><th>ボランティア団体が、国際交流協会や公民館の会場を借りて教室を開く</th><td><b class="free">無料</b>　運営がボランティアなので、無料のクラスIDを使えます。</td></tr>
<tr><th>NPOが、自治体からの受託事業として日本語教室を運営する</th><td><b class="paid">有料</b>　運営がNPOでも、公費による事業だからです。メールでご相談ください。</td></tr>
<tr><th>NPOや企業が、指定管理で図書館や交流施設を運営する</th><td><b class="paid">有料</b>　施設での利用として、メールでご相談ください。</td></tr>
</table>
<p>どちらか迷うときは、申し込む前に <a href="mailto:info@efa-japan.org">info@efa-japan.org</a> へおたずねください。くわしい条件と申し込みは、{ask % up}にあります。</p>
<h2>はじめる前に確かめること</h2>
<ul><li><b>端末</b>：Chromebook、iPad、Windows、Android のブラウザで読めます。アプリは入れません。</li><li><b>音</b>：何人かで同時に使うときは、イヤホンがあると聞きやすくなります。</li><li><b>学校のフィルタリング</b>：許可が必要なアドレスは、{ask % up}に載せています。</li></ul>
<h2>家庭でも続けてもらう</h2>
<p>教室で読んだ本を、家でもう一度。家族にとっても、自分のことばで子どもに読んであげられる機会になります。ことばごとのページを、おたよりや連絡アプリで送ってください。</p>
{lang_tiles(langs, books, up)}
<div class="next">{yomi % '../yomikikase/'}</div>'''
    return [
        guide_page('books/guide/', '先生・支援者の方へ｜外国につながる子どものための無料の多言語絵本 OurDAISY',
                   '外国につながる子どもの学習支援、日本語指導、母語支援、読み聞かせに使える無料の多言語電子図書館 OurDAISY のご案内。母語の読み聞かせのやり方、教室での使い方、リンク用の紹介文も。',
                   '先生・支援する方へ', '外国につながる子どもと、絵本を楽しむために', hub, '', ill),
        guide_page('books/guide/yomikikase/', '母語の読み聞かせのやり方｜その言語が話せない先生・支援者にもできる5つの手順 OurDAISY',
                   '外国につながる子どもへの、母語と日本語の読み聞かせのやり方。その言語が話せなくてもできる5つの手順、子どもの様子に合わせた読み方、声のかけ方、気をつけることをまとめました。無料で試せる絵本つき。',
                   '母語の読み聞かせの<em>やり方</em>', 'その言語が話せない先生や支援者にもできる、5つの手順', how, '読(よ)み聞(き)かせの やり方(かた)', fan(some[:4])),
        guide_page('books/guide/kyoushitsu/', '日本語教室・国際教室での多言語絵本の使い方｜15分の進め方とクラスID OurDAISY',
                   '日本語教室、国際教室、母語教室、学校図書館での多言語絵本の使い方。15分の進め方、場面ごとの使い方、「クラスID」が無料の団体と有料の団体、端末やフィルタリングの準備をまとめました。',
                   '日本語教室・国際教室での<em>使い方</em>', '多言語の絵本を、1回15分から', use, '教室(きょうしつ)での 使(つか)い方(かた)', fan(some[4:8]))]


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
    trial, seen = json.loads((ROOT / 'tools' / 'trial_books.json').read_text(encoding='utf-8')), {}
    for b in books:       # n：その言語の何冊目のおためしか（一覧で、ことばが かたよらないように並べる）
        b['trial'] = b['id'] in trial
        if b['trial']:
            b['n'] = seen[b['lang'][1]] = seen.get(b['lang'][1], 0) + 1
    easy = {}
    for ln in (ROOT / 'tools' / 'book_easy.tsv').read_text(encoding='utf-8').splitlines():
        c = ln.split('\t')
        if len(c) == 3:
            easy[c[0]] = c[1:]
    for b in books:       # 題が一覧で直されていたら、ふりがなつきの題は使わない
        t, b['easy'] = easy.get(b['id'], ('', ''))
        b['jpr'] = t if plain(t) == b['jp'] else b['jp']
    top = (ROOT / 'index.html').read_text(encoding='utf-8')
    langs, pages = [], []
    for l in LANGS:
        n = sum(b['lang'] is l for b in books)
        if n:
            langs.append((l, n))
    for l, _ in langs:
        m = re.search(r'<li lang="%s"><b>[^<]*</b>([^<]+)</li>' % l[2], top)      # トップの「それぞれの ことばで せつめい」の文
        mine = [b for b in books if b['lang'] is l]
        pages.append(lang_page(l, sorted(mine, key=lambda b: not b['trial']), langs, html.unescape(m.group(1)) if m else '', books))
        for i, b in enumerate(mine):       # 「ほかの本」は次の4冊（どの本にも、同じ数だけ入口ができる）
            same = [mine[(i + j) % len(mine)] for j in range(1, min(5, len(mine)))]
            pages.append(book_page(b, same, video.get(b['id'])))
    pages.insert(0, index_page(books, langs))
    pages[1:1] = guide_pages(books, langs)

    (OUT / 'try.json').write_text(json.dumps([{'id': b['id'], 't': b['title'], 'jp': b['jp'], 'l': b['lang'][1]} for b in books if b['trial']],
                                             ensure_ascii=False, indent=0) + '\n', encoding='utf-8')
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
