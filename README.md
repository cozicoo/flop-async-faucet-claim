# FLOP Async Faucet Claim

Script + skill untuk AI agent agar bisa klaim faucet **FLOP Testnet** (jalur agent) dengan cara yang lebih sabar dan aman: pakai mode `async: true` dan retry tertib mengikuti jeda `Retry-After` dari server, memakai ulang **satu nonce + satu tanda tangan** yang sama.

Isi repo:

| File | Fungsi |
|---|---|
| `faucet_async_claim.py` | Script klaim async (Python standar, tanpa dependensi tambahan). |
| `SKILL.md` | Instruksi untuk AI agent (Grok Bot, Cursor, Claude, OpenClaw, Antigravity, dll). |
| `README.md` | Tutorial ini. |

---

## 1. Apa itu repo ini & kenapa pakai cara ini?

CLI bawaan `flop-agent-skill` biasanya mengirim klaim faucet secara **sinkron, sekali jalan**. Kalau kapasitas faucet sedang penuh, server langsung menolak dengan:

```
HTTP 503  {"reason": "faucet_busy", "retryAfterSeconds": 33}
```

Padahal endpoint klaim agent `POST https://faucet.flop.network/v1/testnet/agent-claims` mendukung mode `"async": true` dan, saat sibuk, selalu memberi tahu **kapan boleh coba lagi** lewat header `Retry-After` / field `retryAfterSeconds` (biasanya sekitar 20–36 detik).

Script ini memanfaatkan itu:

1. **Satu nonce + satu tanda tangan.** Pesan klaim `flop-faucet-agent/v1|<genesis>|<alamat>|<nonce>` ditandatangani **sekali saja**.
2. **Retry tertib.** Payload yang sama persis dikirim ulang setiap kali kena `503 faucet_busy`, dengan jeda `max(Retry-After, --min-wait)` + jitter acak 1–3 detik. Jadi kita "ngetuk" lagi tiap kali server bilang boleh, tanpa spam brutal.
3. **Polling otomatis.** Kalau request diterima (`HTTP 200/202` + `receipt`), script memantau `GET /v1/testnet/agent-claims/status` sampai klaim masuk blok, lalu mencetak jumlah FLOP dan tx hash.

### Apakah aman?

Ya, selama kamu memakai script dari repo ini (atau yang kamu tulis sendiri) dan **tidak** menjalankan script jadi dari sumber tak dikenal.

- Tanda tangan hanya lewat perintah resmi **`flop_wallet.py sign-text`** dari `flop-agent-skill`, memakai sesi unlock lokal yang sudah kamu buka sendiri. Script **tidak pernah** membaca file wallet (ciphertext), seed phrase, private key, atau password.
- Tidak ada transaksi keluar, transfer dana, atau escrow. Yang dikirim ke server hanya alamat publik, nonce, dan tanda tangan pesan klaim.
- `signature`, `receipt`, dan header `Authorization` tidak pernah ditulis ke log.
- HTTP redirect dimatikan supaya `Authorization: Bearer <receipt>` tidak pernah diteruskan ke domain lain.
- **Rem pengaman keras**: script langsung berhenti kalau server menjawab `429` (rate limit), `403`, halaman HTML/Cloudflare, `400`/`401`, `503` dengan alasan selain `faucet_busy`, atau kalau batas `--max-attempts` tercapai.

> ⚠️ Hati-hati dengan script/skill "faucet" dari orang lain di X atau GitHub. Selalu baca isinya dulu; jangan pernah memasukkan seed phrase atau password ke script apa pun.

---

## 2. Prasyarat

1. **`flop-agent-skill`** sudah terpasang, lengkap dengan virtualenv Python (`.venv`) dan `flop_wallet.py`.
2. **Wallet FLOP sudah dibuat** di `flop-agent-skill` (contohnya dengan nama `my-wallet`).
3. **Windows + PowerShell** (contoh di bawah pakai PowerShell; di Linux/macOS tinggal ganti path `.venv/bin/python`).
4. Koneksi internet ke `https://faucet.flop.network`.

---

## 3. Cara Pasang Skill (`SKILL.md`) di AI Agent

Dengan memasang skill ini, agent kamu tahu aturan keamanan, alur, dan cara menjalankan script tanpa perlu dijelaskan ulang.

### Cara 1 — Paling gampang: kirim/tempel ke agent

1. Download atau buka file `SKILL.md` dari repo ini, atau salin link raw-nya:
   ```
   https://raw.githubusercontent.com/cozicoo/flop-async-faucet-claim/main/SKILL.md
   ```
2. Kirim/tempel file (atau link) tersebut ke agent kamu (Grok Bot / Cursor / Claude / OpenClaw / Antigravity).
3. Bilang ke agent, misalnya:
   > "Simpan ini sebagai skill `flop-async-faucet-claim` dan ikuti aturannya setiap kali aku minta klaim faucet FLOP."

### Cara 2 — Folder skills lokal

1. Cari direktori skills milik agent kamu (lokasinya beda-beda tiap agent; lihat dokumentasi agent tersebut).
2. Buat folder baru bernama `flop-async-faucet-claim/` di dalam direktori skills itu.
3. Taruh `SKILL.md` di dalam folder tersebut, sehingga strukturnya:
   ```
   <folder-skills-agent>/
   └── flop-async-faucet-claim/
       └── SKILL.md
   ```
4. Restart / muat ulang agent bila perlu, lalu minta agent menjalankan skill `flop-async-faucet-claim`.

---

## 4. Cara Pasang & Jalankan Script Secara Langsung (Windows PowerShell)

### Langkah 1 — Copy script ke folder `flop-agent-skill`

Download `faucet_async_claim.py` dari repo ini, lalu taruh **di folder yang sama dengan `flop_wallet.py`** (folder `flop-agent-skill`). Script mencari `flop_wallet.py` di folder tempat dirinya berada.

### Langkah 2 — Siapkan path & unlock wallet

```powershell
# Ganti dengan lokasi folder flop-agent-skill kamu
$FA = "<PATH_KE_FOLDER_FLOP_AGENT_SKILL>"
# Ganti dengan nama wallet kamu
$W  = "<NAMA_WALLET>"

# Cek status wallet (read-only)
& "$FA\.venv\Scripts\python.exe" "$FA\flop_wallet.py" status --name $W

# Unlock wallet selama 24 jam (password diketik di pop-up/terminal lokal)
& "$FA\.venv\Scripts\python.exe" "$FA\flop_wallet.py" unlock --name $W --hours 24
```

> 🔒 **Jangan pernah** mengetik password atau seed phrase di chat dengan AI. Unlock selalu dilakukan sendiri lewat pop-up/terminal lokal.

### Langkah 3 — Tes dulu pakai `--dry-run`

Dry-run hanya mengecek status wallet dan `/chain` faucet. **Tidak** menandatangani dan **tidak** mengirim klaim.

```powershell
& "$FA\.venv\Scripts\python.exe" -u "$FA\faucet_async_claim.py" --name $W --network testnet --dry-run
```

Yang diharapkan: baris seperti `Faucet /chain OK: testnet, genesis cocok, asyncClaims=True.` lalu `DRY-RUN: ... Selesai.`

### Langkah 4 — Jalankan 1 sesi klaim

```powershell
& "$FA\.venv\Scripts\python.exe" -u "$FA\faucet_async_claim.py" --name $W --network testnet --max-attempts 40 --min-wait 25 --default-wait 33
```

- Maksimal 40 percobaan, sekitar 20 menit.
- Selama faucet penuh kamu akan melihat `503 faucet_busy` berulang — itu normal.
- Kalau berhasil, muncul `BERHASIL: klaim cair. amount=... FLOP tx=...`.
- Kalau belum tembus setelah 40 percobaan, script berhenti sendiri (exit `3`). Coba lagi nanti.

Opsi yang tersedia:

| Opsi | Default | Keterangan |
|---|---|---|
| `--name` | *(wajib)* | Nama wallet lokal di `flop-agent-skill`. |
| `--network` | `testnet` | Hanya `testnet`. |
| `--max-attempts` | `40` | Jumlah maksimal percobaan kirim klaim. |
| `--min-wait` | `25` | Jeda minimal (detik) antar percobaan. |
| `--default-wait` | `33` | Jeda (detik) kalau server tidak memberi `Retry-After`. |
| `--nonce` | otomatis | Pakai nonce lama untuk rekonsiliasi (opsional). |
| `--dry-run` | mati | Cek saja, tanpa tanda tangan dan tanpa klaim. |

### Langkah 5 (opsional) — Pakai di routine otomatis tiap 10 menit

Kalau kamu (atau agent kamu) mau menjalankan script ini otomatis tiap 10 menit:

- Pakai burst lebih pendek: `--max-attempts 15` (sekitar 7–8 menit) supaya selesai sebelum interval berikutnya.
  ```powershell
  & "$FA\.venv\Scripts\python.exe" -u "$FA\faucet_async_claim.py" --name $W --network testnet --max-attempts 15 --min-wait 25 --default-wait 33
  ```
- **Cek proses duplikat** sebelum memulai burst baru, supaya tidak ada 2 script jalan bersamaan:
  ```powershell
  Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*faucet_async_claim.py*" }
  ```
  Kalau ada hasil, tunggu proses itu selesai dulu.
- Setelah klaim **berhasil**, faucet jalur agent biasanya punya **cooldown 24 jam per alamat**. Jeda routine sampai cooldown lewat supaya tidak mengirim percobaan sia-sia.
- Setelah sukses, cek ulang saldo on-chain untuk memastikan saldo benar-benar bertambah.

---

## 5. Log

Setiap kejadian dicatat ke `state/async_claim.jsonl` di folder `flop-agent-skill` (atau folder dari env `FLOP_AGENT_STATE`). File `state/log.jsonl` milik CLI bawaan tidak disentuh. Field sensitif (`signature`, `receipt`, `secret`, `authorization`) selalu dibuang dari log.

---

## 6. Aturan Keamanan & Kode Exit

### Aturan keamanan

1. Jangan pernah membaca file wallet, sesi unlock, seed phrase, atau private key secara langsung.
2. Jangan pernah membagikan password/seed di chat.
3. Tanda tangan hanya lewat `flop_wallet.py sign-text`.
4. Jangan menjalankan script klaim dari sumber yang tidak kamu percaya.
5. Hormati rem pengaman: kalau kena `429`/Cloudflare, jangan langsung ulang terus-menerus; tunggu dulu (misalnya 12 jam).

### Kode exit

| Kode | Arti |
|---|---|
| `0` | Sukses — klaim cair (atau dry-run selesai normal). |
| `1` | Gagal — misalnya wallet tidak ditemukan, `/chain` tidak cocok, tanda tangan gagal, atau klaim ditolak. |
| `2` | Wallet masih terkunci — unlock dulu, lalu jalankan lagi. |
| `3` | Berhenti oleh rem pengaman (`429`, `403`, Cloudflare/HTML, `400`, `401`, dll.), `--max-attempts` tercapai, atau dihentikan manual (Ctrl+C). |
| `4` | Error jaringan / status tidak pasti — cek saldo dan log (nonce tersimpan) sebelum mencoba lagi. |

Cek kode exit di PowerShell setelah script selesai:

```powershell
$LASTEXITCODE
```

---

## Disclaimer

Ini alat tidak resmi untuk FLOP Testnet. Aturan faucet (kapasitas, cooldown, jumlah klaim) bisa berubah sewaktu-waktu. Gunakan dengan wajar dan ikuti aturan dari tim FLOP.
