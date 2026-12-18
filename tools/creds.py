"""認証情報（鍵）の読みこみ。鍵の中身は画面・ログに出さない。

手元：report_src\\meta_token.txt / yahoo_token.txt を読む（JSONでも「名前: 値」「名前=値」でも、トークン1行だけでもOK）
GitHub：シークレット META_TOKEN / YAHOO_CREDENTIALS（JSON）を環境変数で受け取る
"""
import json
import os
import re

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'report_src')


def _pairs(text):
    """ファイルの中身を {小文字の名前: 値} にする"""
    text = text.strip().lstrip('﻿')
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return {str(k).strip().lower(): str(v).strip() for k, v in obj.items()}
    except ValueError:
        pass
    out = {}
    for line in text.splitlines():
        m = re.match(r'\s*([^:=：＝]+?)\s*[:=：＝]\s*(.+?)\s*$', line)
        if m:
            out[m.group(1).strip().lower()] = m.group(2).strip().strip('"\'')
    return out


def _find(pairs, *words):
    for k, v in pairs.items():
        kk = k.replace(' ', '').replace('_', '').replace('-', '')
        if any(w in kk for w in words):
            return v
    return None


def _read(name):
    path = os.path.join(SRC, name)
    if not os.path.exists(path):
        return None
    with open(path, encoding='utf-8-sig') as f:
        return f.read()


def meta_token():
    """メタのトークン（なければ None）"""
    if os.environ.get('META_TOKEN'):
        return os.environ['META_TOKEN'].strip()
    text = _read('meta_token.txt')
    if not text:
        return None
    pairs = _pairs(text)
    tok = _find(pairs, 'accesstoken', 'token', 'トークン')
    if tok:
        return tok
    # 名前なしで長い文字が1つだけ書いてある形
    words = [w for w in re.split(r'\s+', text) if len(w) > 50]
    return words[0] if len(words) == 1 else None


def yahoo():
    """Yahoo!の {client_id, client_secret, refresh_token, account_id, base_account_id}（なければ None）"""
    if os.environ.get('YAHOO_CREDENTIALS'):
        pairs = _pairs(os.environ['YAHOO_CREDENTIALS'])
    else:
        text = _read('yahoo_token.txt')
        if not text:
            return None
        pairs = _pairs(text)
    c = {
        'client_id': _find(pairs, 'clientid', 'クライアントid', 'アプリケーションid', 'appid'),
        'client_secret': _find(pairs, 'clientsecret', 'シークレット', 'secret'),
        'refresh_token': _find(pairs, 'refreshtoken', 'リフレッシュ'),
        'account_id': _find({k: v for k, v in pairs.items()
                             if not any(w in k for w in ('mcc', 'base', 'ベース'))},
                            'accountid', 'アカウントid', '広告アカウント'),
        'base_account_id': _find(pairs, 'baseaccount', 'mcc', 'ベースアカウント'),
    }
    return c


def missing(c):
    return [k for k in ('client_id', 'client_secret', 'refresh_token', 'account_id') if not (c or {}).get(k)]


def hide(text, *secrets):
    """エラー文などに鍵がまざっていたら伏せる"""
    for s in secrets:
        if s and len(s) > 6:
            text = text.replace(s, s[:3] + '…(伏せ字)')
    return text
