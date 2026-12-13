#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
faucet_async_claim.py - klaim faucet FLOP Testnet lewat jalur async, dengan retry aman.

Alur:
  1. Cek wallet lewat "flop_wallet.py status" (read-only). Kalau terkunci -> berhenti, tanpa pop-up.
  2. Cek /chain faucet: network testnet + genesis D10.
  3. Buat SATU nonce, tanda tangani SATU pesan
       flop-faucet-agent/v1|<genesis>|<address>|<nonce>
     lewat "flop_wallet.py sign-text" (sesi unlock yang sudah aktif; file wallet tidak dibaca langsung).
  4. POST https://faucet.flop.network/v1/testnet/agent-claims
       {"address", "nonce", "signature", "async": true}
     - 503 faucet_busy : tunggu max(retryAfter, --min-wait) + jitter 1-3 dtk, kirim ulang payload SAMA.
     - 200/202 + receipt: poll GET /v1/testnet/agent-claims/status (Authorization: Bearer <receipt>).
  Rem keras: berhenti pada 429, 403, halaman HTML/Cloudflare, respons non-JSON, 400, 401,
  alasan selain faucet_busy, atau setelah --max-attempts.
  Tidak ada transaksi, transfer, atau escrow. Log: state/async_claim.jsonl (log.jsonl tidak disentuh).
"""
import argparse
import json
import math
import os
import random
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
WALLET_SCRIPT = os.path.join(HERE, "flop_wallet.py")
STATE_DIR = os.environ.get("FLOP_AGENT_STATE") or os.path.join(HERE, "state")
LOG_PATH = os.path.join(STATE_DIR, "async_claim.jsonl")
FAUCET = "https://faucet.flop.network"
CLAIM_PATH = "/v1/testnet/agent-claims"
STATUS_PATH = CLAIM_PATH + "/status"
D10_GENESIS = "0x918abd58fb16306b30ef3886514cfaebffecb4de43e82b6f8ec4795c43cfd800"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) flop-agent-async/1.0"
WIB = timezone(timedelta(hours=7))
RECEIPT_RE = re.compile(r"^0x[0-9a-f]{32}$")
SIG_RE = re.compile(r"^0x[0-9a-fA-F]{128,132}$")
NONCE_RE = re.compile(r"^(0|[1-9][0-9]{0,18})$")
MAX_POLL_SECONDS = 20 * 60
MAX_NET_ERRORS = 3

EXIT_OK, EXIT_FAIL, EXIT_LOCKED, EXIT_STOPPED, EXIT_UNKNOWN = 0, 1, 2, 3, 4


def now_wib():
    return datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S WIB")


def say(msg):
    print("[%s] %s" % (now_wib(), msg), flush=True)


def log_event(kind, **data):
    rec = {"ts": datetime.now(WIB).isoformat(timespec="seconds"), "event": kind}
    for k, v in data.items():
        if k.lower() in ("signature", "receipt", "secret", "authorization"):
            continue
        rec[k] = v
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError as e:
        say("Peringatan: log tidak bisa ditulis (%s)." % type(e).__name__)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # jangan pernah meneruskan receipt/Bearer ke URL lain


_OPENER = urllib.request.build_opener(_NoRedirect)


def http(method, url, body=None, headers=None, timeout=60):
    """Return (status, headers_lower, text, json_or_None). status 0 = network error."""
    h = {"User-Agent": UA, "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            st, hd, raw = r.status, r.headers, r.read(2 * 1024 * 1024)
    except urllib.error.HTTPError as e:
        st, hd = e.code, e.headers
        try:
            raw = e.read(1024 * 1024)
        except Exception:
            raw = b""
    except Exception as e:
        return 0, {}, "%s: %s" % (type(e).__name__, str(e)[:200]), None
    hd = {k.lower(): v for k, v in (hd.items() if hd else [])}
    text = raw.decode("utf-8", "replace")
    try:
        j = json.loads(text)
    except Exception:
        j = None
    return st, hd, text, j


def is_block_page(hd, text, j):
    ct = (hd.get("content-type") or "").lower()
    if j is None and ("html" in ct or text.lstrip().startswith("<")):
        return True
    if j is None and ("cloudflare" in text.lower() or "cf-ray" in hd and "json" not in ct):
        return True
    return False


def retry_seconds(hd, j, default):
    vals = []
    if isinstance(j, dict):
        for k in ("retryAfterSeconds", "retry_after_seconds"):
            if j.get(k) is not None:
                vals.append(j.get(k))
        d = j.get("details")
        if isinstance(d, dict) and d.get("retryAfterSeconds") is not None:
            vals.append(d.get("retryAfterSeconds"))
    if hd.get("retry-after"):
        ra = hd["retry-after"].strip()
        if ra.isdigit():
            vals.append(int(ra))
        else:
            try:
                from email.utils import parsedate_to_datetime
                vals.append(math.ceil((parsedate_to_datetime(ra) - datetime.now(timezone.utc)).total_seconds()))
            except Exception:
                pass
    for v in vals:
        try:
            f = float(v)
            if math.isfinite(f) and f >= 0:
                return f, True
        except Exception:
            continue
    return float(default), False


def wallet_cmd(args, timeout=120):
    p = subprocess.run([sys.executable, "-u", WALLET_SCRIPT] + args, capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace", timeout=timeout)
    out = p.stdout or ""
    dec = json.JSONDecoder()
    for i, ch in enumerate(out):
        if ch in "{[":
            try:
                j, _ = dec.raw_decode(out[i:])
                return p.returncode, j
            except Exception:
                continue
    return p.returncode, {"ok": False, "error": "output flop_wallet tidak terbaca"}


def wallet_status(name):
    code, j = wallet_cmd(["status", "--name", name], timeout=60)
    for w in (j or {}).get("wallets") or []:
        if w.get("name") == name:
            return w
    return None


def sign_claim(name, message):
    tmp = os.path.join(STATE_DIR, "async-msg-%s.txt" % secrets.token_hex(6))
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(message)
    try:
        code, j = wallet_cmd(["sign-text", "--name", name, "--message-file", tmp,
                              "--purpose", "faucet-agent", "--network", "testnet"], timeout=600)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    return code, j


def brief(j, text):
    if isinstance(j, dict):
        keep = {k: j[k] for k in ("success", "status", "reason", "action", "error", "queue", "amount",
                                  "txHash", "transferStatus", "retryAfterSeconds") if k in j}
        return json.dumps(keep, ensure_ascii=False)[:400]
    return (text or "").strip().replace("\n", " ")[:160]


def poll_receipt(receipt, a, nonce):
    deadline = time.time() + MAX_POLL_SECONDS
    n, net_err = 0, 0
    while True:
        n += 1
        st, hd, text, j = http("GET", FAUCET + STATUS_PATH, headers={"Authorization": "Bearer " + receipt}, timeout=60)
        if st == 0:
            net_err += 1
            say("Poll #%d: gangguan jaringan (%s)." % (n, text))
            if net_err > MAX_NET_ERRORS or time.time() > deadline:
                return EXIT_UNKNOWN, "status receipt tidak bisa dibaca; klaim mungkin masih diproses"
            time.sleep(7)
            continue
        if is_block_page(hd, text, j) or st in (400, 401, 403, 429):
            say("Poll #%d: STOP - HTTP %s %s" % (n, st, "(halaman blokir/HTML)" if is_block_page(hd, text, j) else brief(j, text)))
            log_event("poll_stop", nonce=nonce, http=st, body=brief(j, text))
            return EXIT_STOPPED, "polling dihentikan (HTTP %s)" % st
        if st == 200 and isinstance(j, dict) and j.get("success") is True:
            say("BERHASIL: klaim cair. amount=%s FLOP tx=%s status=%s" % (j.get("amount"), j.get("txHash"), j.get("status")))
            log_event("success", nonce=nonce, amount=j.get("amount"), txHash=j.get("txHash"), status=j.get("status"))
            return EXIT_OK, "sukses"
        if st == 202 or (st == 503 and isinstance(j, dict) and (j.get("queue") == "busy" or j.get("status") == "pending")) \
                or (st == 200 and isinstance(j, dict) and j.get("status") == "pending"):
            if time.time() > deadline:
                say("Polling melewati %d menit; berhenti. Receipt tetap berlaku, cek saldo nanti." % (MAX_POLL_SECONDS // 60))
                log_event("poll_timeout", nonce=nonce, polls=n)
                return EXIT_UNKNOWN, "masih pending setelah batas waktu polling"
            ra, have = retry_seconds(hd, j, 7)
            delay = max(5.0, min(ra, 30.0)) if have else random.uniform(5, 10)
            say("Poll #%d: masih diproses (HTTP %s). Cek lagi dalam %.0f dtk." % (n, st, delay))
            time.sleep(delay)
            continue
        if st >= 500 or st == 408:
            net_err += 1
            say("Poll #%d: HTTP %s %s (status belum pasti)." % (n, st, brief(j, text)))
            if net_err > MAX_NET_ERRORS or time.time() > deadline:
                log_event("poll_unknown", nonce=nonce, http=st, body=brief(j, text))
                return EXIT_UNKNOWN, "status receipt tidak jelas"
            time.sleep(8)
            continue
        # final refusal / failure reported by the status endpoint
        say("Poll #%d: klaim tidak cair - HTTP %s %s" % (n, st, brief(j, text)))
        log_event("poll_failed", nonce=nonce, http=st, body=brief(j, text))
        return EXIT_FAIL, "klaim gagal menurut status"


def main():
    ap = argparse.ArgumentParser(description="Klaim faucet FLOP Testnet (async, retry aman, nonce sama).")
    ap.add_argument("--name", required=True, help="nama wallet lokal di flop-agent-skill (wajib)")
    ap.add_argument("--network", default="testnet", choices=["testnet"])
    ap.add_argument("--max-attempts", type=int, default=40)
    ap.add_argument("--min-wait", type=float, default=25)
    ap.add_argument("--default-wait", type=float, default=33)
    ap.add_argument("--nonce", default=None, help="pakai nonce lama untuk rekonsiliasi (opsional)")
    ap.add_argument("--dry-run", action="store_true", help="cek saja: tidak tanda tangan, tidak POST klaim")
    a = ap.parse_args()
    if a.max_attempts < 1:
        say("--max-attempts minimal 1.")
        return EXIT_FAIL

    say("Mulai klaim async faucet FLOP %s untuk wallet '%s'%s." % (a.network, a.name, " (DRY-RUN)" if a.dry_run else ""))
    log_event("start", name=a.name, dryRun=a.dry_run, maxAttempts=a.max_attempts)

    w = wallet_status(a.name)
    if not w or not w.get("address"):
        say("Wallet '%s' tidak ditemukan. Berhenti." % a.name)
        log_event("no_wallet", name=a.name)
        return EXIT_FAIL
    addr = w["address"]
    say("Wallet %s: %s | unlock: %s%s" % (a.name, addr, "AKTIF" if w.get("unlocked") else "TERKUNCI",
                                         (" sampai " + w["unlockExpiresAtWIB"]) if w.get("unlockExpiresAtWIB") else ""))

    st, hd, text, chain = http("GET", FAUCET + "/chain", timeout=30)
    if st != 200 or not isinstance(chain, dict):
        say("Tidak bisa membaca /chain faucet (HTTP %s). Tidak ada yang dikirim." % st)
        log_event("chain_unreadable", http=st)
        return EXIT_FAIL
    genesis = str(chain.get("genesisHash") or "").lower()
    if chain.get("network") != "testnet" or genesis != D10_GENESIS:
        say("Faucet bukan Testnet D10 (network=%s genesis=%s). Berhenti." % (chain.get("network"), genesis))
        log_event("chain_mismatch", network=chain.get("network"), genesis=genesis)
        return EXIT_FAIL
    say("Faucet /chain OK: testnet, genesis cocok, asyncClaims=%s." % chain.get("asyncClaims"))

    nonce = a.nonce or str(int(time.time() * 1000))
    if not NONCE_RE.match(nonce):
        say("Nonce tidak valid (harus angka desimal 1-19 digit).")
        return EXIT_FAIL
    message = "|".join(["flop-faucet-agent/v1", D10_GENESIS, addr, nonce])
    say("Pesan klaim: %s" % message)

    if a.dry_run:
        say("DRY-RUN: tidak ada tanda tangan dan tidak ada POST klaim. Selesai.")
        log_event("dry_run", address=addr, nonce=nonce, unlocked=bool(w.get("unlocked")))
        return EXIT_OK

    if not w.get("unlocked"):
        say("Wallet '%s' masih TERKUNCI. Unlock dulu lewat pop-up (flop_wallet.py unlock --name %s), lalu jalankan lagi. "
            "Tidak ada pop-up yang dibuka dan tidak ada yang dikirim." % (a.name, a.name))
        log_event("locked", name=a.name)
        return EXIT_LOCKED

    code, sj = sign_claim(a.name, message)
    sig = (sj or {}).get("signature")
    if code != 0 or not (sj or {}).get("ok") or not isinstance(sig, str) or not SIG_RE.match(sig):
        say("Tanda tangan gagal: %s. Tidak ada yang dikirim." % ((sj or {}).get("error") or (sj or {}).get("status") or code))
        log_event("sign_failed", code=code)
        return EXIT_FAIL
    if sj.get("address") and sj["address"] != addr:
        say("Alamat penanda tangan beda dengan wallet. Berhenti.")
        return EXIT_FAIL
    say("Tanda tangan OK (sekali saja, dipakai ulang untuk semua retry). Nonce: %s" % nonce)
    log_event("signed", address=addr, nonce=nonce)

    payload = {"address": addr, "nonce": nonce, "signature": sig, "async": True}
    net_err = 0
    for attempt in range(1, a.max_attempts + 1):
        st, hd, text, j = http("POST", FAUCET + CLAIM_PATH, payload, timeout=90)
        reason = j.get("reason") if isinstance(j, dict) else None

        if st == 0:
            net_err += 1
            say("Percobaan %d/%d: gangguan jaringan (%s). Hasil belum pasti; kirim ulang payload SAMA." % (attempt, a.max_attempts, text))
            log_event("net_error", nonce=nonce, attempt=attempt)
            if net_err > MAX_NET_ERRORS:
                say("STOP: terlalu banyak gangguan jaringan. Nonce %s disimpan di log untuk rekonsiliasi." % nonce)
                return EXIT_UNKNOWN
            time.sleep(a.default_wait)
            continue

        if is_block_page(hd, text, j):
            say("Percobaan %d/%d: STOP - HTTP %s halaman blokir/HTML (Cloudflare?). Tidak diulang." % (attempt, a.max_attempts, st))
            log_event("stop_block_page", nonce=nonce, attempt=attempt, http=st)
            return EXIT_STOPPED
        if st in (400, 401, 403, 429):
            say("Percobaan %d/%d: STOP - HTTP %s %s" % (attempt, a.max_attempts, st, brief(j, text)))
            log_event("stop_http", nonce=nonce, attempt=attempt, http=st, reason=reason, body=brief(j, text))
            return EXIT_STOPPED

        receipt = j.get("receipt") if isinstance(j, dict) else None
        if st in (200, 202) and isinstance(receipt, str) and RECEIPT_RE.match(receipt):
            say("Percobaan %d/%d: klaim DITERIMA (HTTP %s), dapat receipt. Memantau status..." % (attempt, a.max_attempts, st))
            log_event("accepted_async", nonce=nonce, attempt=attempt, http=st)
            rc, msg = poll_receipt(receipt, a, nonce)
            say("Selesai: %s." % msg)
            return rc
        if st == 200 and isinstance(j, dict) and j.get("success") is True:
            say("Percobaan %d/%d: BERHASIL (HTTP 200). amount=%s FLOP tx=%s status=%s" % (
                attempt, a.max_attempts, j.get("amount"), j.get("txHash"), j.get("status")))
            log_event("success", nonce=nonce, attempt=attempt, amount=j.get("amount"), txHash=j.get("txHash"), status=j.get("status"))
            return EXIT_OK

        if st == 503 and reason == "faucet_busy":
            ra, have = retry_seconds(hd, j, a.default_wait)
            wait = max(ra, a.min_wait) + random.uniform(1, 3)
            log_event("busy", nonce=nonce, attempt=attempt, retryAfter=ra if have else None, wait=round(wait, 1))
            if attempt >= a.max_attempts:
                break
            say("Percobaan %d/%d: 503 faucet_busy (server minta tunggu %s dtk). Tunggu %.0f dtk, lalu kirim ulang nonce & signature yang sama." % (
                attempt, a.max_attempts, ("%g" % ra) if have else "?", wait))
            time.sleep(wait)
            continue

        if st in (202, 200):
            say("Percobaan %d/%d: HTTP %s tanpa receipt/hasil yang jelas: %s. Berhenti; cek saldo sebelum mencoba lagi." % (
                attempt, a.max_attempts, st, brief(j, text)))
            log_event("unclear_2xx", nonce=nonce, attempt=attempt, http=st, body=brief(j, text))
            return EXIT_UNKNOWN
        if st >= 500 or st == 408:
            net_err += 1
            say("Percobaan %d/%d: HTTP %s %s. Hasil belum pasti." % (attempt, a.max_attempts, st, brief(j, text)))
            log_event("server_error", nonce=nonce, attempt=attempt, http=st, reason=reason)
            if net_err > MAX_NET_ERRORS:
                say("STOP: server error berulang. Nonce %s ada di log untuk rekonsiliasi." % nonce)
                return EXIT_UNKNOWN
            time.sleep(max(a.min_wait, a.default_wait))
            continue

        say("Percobaan %d/%d: STOP - HTTP %s %s" % (attempt, a.max_attempts, st, brief(j, text)))
        log_event("stop_other", nonce=nonce, attempt=attempt, http=st, reason=reason, body=brief(j, text))
        return EXIT_FAIL

    say("STOP: batas --max-attempts %d tercapai, masih faucet_busy. Nonce %s." % (a.max_attempts, nonce))
    log_event("max_attempts", nonce=nonce, attempts=a.max_attempts)
    return EXIT_STOPPED


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        say("Dihentikan manual (Ctrl+C).")
        log_event("interrupted")
        sys.exit(EXIT_STOPPED)
