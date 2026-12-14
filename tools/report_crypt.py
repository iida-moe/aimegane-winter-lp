"""ウィンターセール レポートの暗号化／復号

  python tools/report_crypt.py seal   … report_src の平文 → report/*.enc（暗号化してGitHub用に置く）
  python tools/report_crypt.py open   … report/*.enc → report_src（復号して手で直せるようにする）
  ※ 毎朝11時にGitHubが data.enc を自動更新するので、手で直す前に必ず git pull → open

パスワードは環境変数 REPORT_PASSWORD、なければ report_src/password.txt から読む。
平文（report_src）はGitHubに上げない。暗号の形式はブラウザ側 report/gate.js と同じ：
  AES-GCM 256bit・鍵は PBKDF2-SHA256（20万回）・{"v":1,"salt","iv","ct"} を base64 で保存。
"""
import base64
import json
import os
import sys

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # github-preview
# 平文はリポジトリの外（ウィンターセールLP\report_src）。GitHub上では使わない
SRC = os.environ.get('REPORT_SRC', os.path.join(os.path.dirname(REPO), 'report_src'))
OUT = os.environ.get('REPORT_OUT', os.path.join(REPO, 'report'))
ITER = 200_000
# 平文ファイル名 → 暗号ファイル名
FILES = {'data.json': 'data.enc', 'summary_body.html': 'summary.enc'}


def password():
    pw = os.environ.get('REPORT_PASSWORD')
    if not pw:
        with open(os.path.join(SRC, 'password.txt'), encoding='utf-8') as f:
            pw = f.read()
    return pw.strip().encode('utf-8')  # 登録のときに付いた改行などは取る


def _key(pw, salt):
    return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=ITER).derive(pw)


def encrypt(plain: bytes, pw: bytes) -> str:
    salt, iv = os.urandom(16), os.urandom(12)
    ct = AESGCM(_key(pw, salt)).encrypt(iv, plain, None)
    b = lambda x: base64.b64encode(x).decode('ascii')
    return json.dumps({'v': 1, 'iter': ITER, 'salt': b(salt), 'iv': b(iv), 'ct': b(ct)})


def decrypt(text: str, pw: bytes) -> bytes:
    d = json.loads(text)
    u = base64.b64decode
    return AESGCM(_key(pw, u(d['salt']))).decrypt(u(d['iv']), u(d['ct']), None)


def seal():
    pw = password()
    for src, enc in FILES.items():
        p = os.path.join(SRC, src)
        if not os.path.exists(p):
            continue
        with open(p, 'rb') as f:
            plain = f.read()
        if src.endswith('.json'):
            json.loads(plain)  # 壊れたJSONは上げない
        with open(os.path.join(OUT, enc), 'w', encoding='ascii', newline='\n') as f:
            f.write(encrypt(plain, pw))
        print('seal', src, '->', enc)


def open_():
    pw = password()
    os.makedirs(SRC, exist_ok=True)
    for src, enc in FILES.items():
        p = os.path.join(OUT, enc)
        if not os.path.exists(p):
            continue
        with open(p, encoding='ascii') as f:
            plain = decrypt(f.read(), pw)
        with open(os.path.join(SRC, src), 'wb') as f:
            f.write(plain)
        print('open', enc, '->', src)


if __name__ == '__main__':
    cmd = sys.argv[1] if len(sys.argv) > 1 else ''
    if cmd == 'seal':
        seal()
    elif cmd == 'open':
        open_()
    else:
        print(__doc__)
        sys.exit(1)
