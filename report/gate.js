/* 社内共有レポートのパスワード画面。
   中身は暗号化して置いてあり（*.enc）、入力したパスワードでブラウザの中だけで開く。
   パスワードはこのファイルにもHTMLにも書かない。形式は report_crypt.py と同じ（AES-GCM・PBKDF2-SHA256）。
   使い方：ReportGate('data.enc').then(function (text) { ... }) */
(function () {
  var KEY = 'winterreport_pw';

  function bytes(b64) {
    var s = atob(b64), a = new Uint8Array(s.length);
    for (var i = 0; i < s.length; i++) a[i] = s.charCodeAt(i);
    return a;
  }

  function decrypt(enc, pw) {
    var subtle = window.crypto.subtle;
    return subtle.importKey('raw', new TextEncoder().encode(pw), 'PBKDF2', false, ['deriveKey'])
      .then(function (base) {
        return subtle.deriveKey(
          { name: 'PBKDF2', salt: bytes(enc.salt), iterations: enc.iter, hash: 'SHA-256' },
          base, { name: 'AES-GCM', length: 256 }, false, ['decrypt']);
      })
      .then(function (key) {
        return subtle.decrypt({ name: 'AES-GCM', iv: bytes(enc.iv) }, key, bytes(enc.ct));
      })
      .then(function (buf) { return new TextDecoder().decode(buf); });
  }

  window.ReportGate = function (file) {
    var gate = document.getElementById('gate');
    var form = document.getElementById('gateForm');
    var input = document.getElementById('gateInput');
    var err = document.getElementById('gateErr');
    var btn = form.querySelector('button');

    var encP = fetch(file + '?v=' + Date.now()).then(function (r) {
      if (!r.ok) throw new Error('load');
      return r.json();
    });

    return new Promise(function (resolve, reject) {
      function open(pw, saved) {
        btn.disabled = true;
        return encP.then(function (enc) {
          return decrypt(enc, pw).then(function (text) {
            try { sessionStorage.setItem(KEY, pw); } catch (e) {}
            document.body.classList.remove('locked');
            gate.style.display = 'none';
            resolve(text);
          }, function () {
            // パスワード違い
            try { sessionStorage.removeItem(KEY); } catch (e) {}
            if (!saved) { err.textContent = 'パスワードが違います'; err.style.display = 'block'; input.value = ''; input.focus(); }
          });
        }, function () {
          err.textContent = 'データを読み込めませんでした。少し時間をおいて、再読み込みしてください。';
          err.style.display = 'block';
          reject(new Error('load'));
        }).then(function () { btn.disabled = false; });
      }

      form.addEventListener('submit', function (e) {
        e.preventDefault();
        err.style.display = 'none';
        open(input.value, false);
      });

      var saved = null;
      try { saved = sessionStorage.getItem(KEY); } catch (e) {}
      if (saved) open(saved, true);
    });
  };
})();
