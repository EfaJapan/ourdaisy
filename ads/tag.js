/* Google の広告（非営利向けの無料枠）から来た人の、登録と「本を開いた」を数える（2026-12-29 案）
   - 広告を押して来た端末でだけ動く。ほかの人の画面では Google に何も送らず、Cookie も置かない
   - 置く所は books/ のページと ads/registered.html だけ。図書館の本を読む画面には置かない
   - 名前・メールアドレスは送らない。人に合わせた広告（追いかける広告）には使わない
   - ID が空のあいだは何もしない。止めるときは ID を空にする */
(function () {
  var ID = 'AW-18664016961';                              // AW-から始まる番号
  var LABEL = { register: '2nmNCOrd-NcdEMGY2cNF', open: '32iaCO3d-NcdEMGY2cNF' };   // 会員登録の完了／本を開いた
  if (!/^AW-\d+$/.test(ID)) return;
  var fromAd = /[?&](gclid|gbraid|wbraid)=/.test(location.search) || /(^|;\s*)_gcl_(aw|gb)=/.test(document.cookie);
  if (!fromAd) return;

  window.dataLayer = window.dataLayer || [];
  function gtag() { dataLayer.push(arguments); }
  gtag('consent', 'default', { ad_storage: 'granted', ad_user_data: 'granted', ad_personalization: 'denied', analytics_storage: 'denied' });
  gtag('js', new Date());
  gtag('config', ID, { allow_ad_personalization_signals: false });
  var s = document.createElement('script');
  s.async = true; s.src = 'https://www.googletagmanager.com/gtag/js?id=' + ID;
  document.head.appendChild(s);

  function send(name) { if (LABEL[name]) gtag('event', 'conversion', { send_to: ID + '/' + LABEL[name], transport_type: 'beacon' }); }
  if (document.documentElement.hasAttribute('data-ad-registered')) { send('register'); return; }
  document.addEventListener('click', function (e) {
    var a = e.target.closest && e.target.closest('a[data-ad-open]');
    if (a) send('open');
  });
})();
