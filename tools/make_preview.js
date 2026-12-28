// 試し読み（index.html の #preview=鍵）の本を、暗号にして preview/ に置く。
//   node tools/make_preview.js <定義.json>
//   定義：{"books":[{"title":"…","sub":"…","editions":[{"label":"…","zh":"…","file":"EPUBの場所"}]}]}
//   鍵は画面に1回だけ出す。リポジトリには置かない。やめるときは preview/<名前>/ を消す
const fs = require('fs'), path = require('path'), crypto = require('crypto');
const def = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const key = crypto.randomBytes(32);
const dir = path.join(__dirname, '..', 'preview', crypto.createHash('sha256').update(key).digest('hex').slice(0, 16));
fs.mkdirSync(dir, { recursive: true });
const put = (n, buf) => {
  const iv = crypto.randomBytes(12), c = crypto.createCipheriv('aes-256-gcm', key, iv);
  fs.writeFileSync(path.join(dir, n + '.bin'), Buffer.concat([iv, c.update(buf), c.final(), c.getAuthTag()]));
};
let n = 0;
for (const b of def.books) for (const e of b.editions) { e.n = ++n; put(n, fs.readFileSync(e.file)); delete e.file; }
put(0, Buffer.from(JSON.stringify(def)));
console.log('dir', path.basename(dir));
console.log('https://ourdaisy.efa-japan.org/#preview=' + key.toString('base64url'));
