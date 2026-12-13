---
name: flop-async-faucet-claim
description: Klaim faucet FLOP Testnet (jalur agent) lewat endpoint async dengan retry aman mengikuti Retry-After server, menggunakan ulang satu nonce & signature, serta polling receipt otomatis tanpa menyentuh file wallet/seed secara langsung.
---

# FLOP Testnet Async Faucet Claim

Skill ini membantu agent membuat dan menjalankan script lokal untuk klaim faucet FLOP Testnet jalur **agent** lewat mode `async: true`.

## Kenapa pakai jalur Async + Retry aman?
- CLI standar `flop-agent-skill` biasanya hanya kirim request sinkron sekali jalan; saat kapasitas faucet penuh, request langsung ditolak `503 faucet_busy`.
- Endpoint `POST https://faucet.flop.network/v1/testnet/agent-claims` mendukung mode `"async": true` dan mengembalikan `Retry-After` / `retryAfterSeconds` (umumnya ~20–36 detik) saat sibuk.
- Dengan membuat **1 nonce + 1 signature** lalu mengirim ulang payload yang sama secara tertib mengikuti `Retry-After` dari server, peluang masuk saat celah slot terbuka jauh lebih besar tanpa spam brutal.
- Jika diterima (`HTTP 200/202` dengan `receipt`), script otomatis polling `GET /v1/testnet/agent-claims/status` dengan header `Authorization: Bearer <receipt>` sampai transaksi masuk blok (`included`).

---

## Prasyarat
1. Sudah terpasang `flop-agent-skill` lokal beserta `.venv` Python dan `flop_wallet.py`.
2. Wallet sudah dibuat dan **di-unlock secara lokal** oleh user lewat pop-up/terminal lokal:
   ```powershell
   & "$FA\.venv\Scripts\python.exe" "$FA\flop_wallet.py" unlock --name <NAMA_WALLET> --hours 24
   ```
   *(Jangan pernah meminta atau mengetik password/seed phrase di dalam chat.)*

---

## Aturan Keamanan Wajib
1. **Jangan pernah** membaca langsung file ciphertext wallet, file sesi unlock, seed phrase, private key, atau folder keyvault apa pun.
2. **Jangan pernah** melakukan transaksi kirim dana, transfer, atau escrow tanpa persetujuan eksplisit user.
3. Tanda tangan **hanya** dilakukan lewat perintah resmi `flop_wallet.py sign-text` menggunakan sesi unlock lokal yang sudah aktif.
4. **Jangan pernah** mencatat `signature`, `receipt`, atau header `Authorization` ke dalam file log.
5. **Matikan HTTP redirect** pada client agar `Authorization: Bearer <receipt>` tidak pernah diteruskan ke domain lain.
6. **Rem pengaman keras (langsung berhenti)** jika server mengembalikan:
   - `HTTP 429` (rate limit / IP cooldown) → berhenti total dan tunggu cooldown (misal 12 jam) sebelum coba lagi.
   - `HTTP 403` atau halaman HTML/Cloudflare / respons non-JSON.
   - `HTTP 400` atau `HTTP 401` (payload/tanda tangan tidak valid).
   - `HTTP 503` dengan alasan selain `faucet_busy`.
   - Batas maksimal percobaan (`--max-attempts`) tercapai.

---

## Spesifikasi Teknis Endpoint & Signing

- **Base URL:** `https://faucet.flop.network`
- **Cek chain:** `GET /chain` → pastikan network `testnet`, `asyncClaims: true`, dan `genesisHash` cocok dengan Testnet D10 (`0x918abd58fb16306b30ef3886514cfaebffecb4de43e82b6f8ec4795c43cfd800`).
- **Format pesan klaim (D10 versioned):**
  ```text
  flop-faucet-agent/v1|<genesisHash>|<SS58_ADDRESS>|<nonce_ms>
  ```
- **Cara tanda tangan lokal:**
  Simpan pesan ke file sementara (UTF-8 tanpa newline tambahan), lalu panggil:
  ```powershell
  & "$FA\.venv\Scripts\python.exe" "$FA\flop_wallet.py" sign-text --name <NAMA_WALLET> --message-file <TEMP_FILE> --purpose faucet-agent --network testnet
  ```
  Ambil signature sr25519 hex (`0x...`, 128–132 hex chars), lalu hapus file sementara tersebut.
- **User-Agent:** gunakan User-Agent non-default (jangan default `Python-urllib/...` karena rawan ditolak Cloudflare error 1010).
- **Request klaim:**
  - `POST https://faucet.flop.network/v1/testnet/agent-claims`
  - Header: `Content-Type: application/json`, `Accept: application/json`
  - Body:
    ```json
    {
      "address": "<SS58_ADDRESS>",
      "nonce": "<nonce_ms>",
      "signature": "0x...",
      "async": true
    }
    ```

---

## Alur Kerja Script (`faucet_async_claim.py`)

Saat diminta membuat atau menjalankan script klaim async, ikuti langkah ini:

1. **Cek status wallet (read-only):**
   Jalankan `flop_wallet.py status --name <NAMA_WALLET>`. Jika terkunci, langsung keluar dengan kode exit `2` tanpa membuka pop-up dan tanpa kirim request.
2. **Validasi `/chain`:**
   Cocokkan network `testnet` dan `genesisHash`.
3. **Buat 1 nonce & tanda tangani 1 kali:**
   Nonce memakai timestamp milidetik (`int(time.time() * 1000)`). Tanda tangani sekali lewat `flop_wallet.py sign-text`.
4. **Loop pengiriman (sampai `--max-attempts`, misal 15–40):**
   - Kirim `POST /v1/testnet/agent-claims` dengan payload yang sama persis (nonce & signature sama).
   - **Jika `HTTP 503` dan `reason == "faucet_busy"`:**
     Baca `retryAfterSeconds` dari JSON atau header `Retry-After` (default `33` detik), pastikan minimal `--min-wait` (misal `25` detik), tambah jitter acak `1–3` detik, tidur, lalu ulangi.
   - **Jika `HTTP 200` atau `202` dengan `receipt` (`^0x[0-9a-f]{32}$`):**
     Masuk ke tahap **Polling Async**:
     - Panggil `GET /v1/testnet/agent-claims/status` dengan `Authorization: Bearer <receipt>`.
     - Selama masih pending (`202`), tunggu mengikuti `Retry-After` (clamp `5–30` detik, atau acak `5–10` detik), maksimal total polling 20 menit.
     - Jika `success: true` (status `included`/selesai), cetak `amount` dan `txHash`, catat ringkasan ke log, lalu keluar dengan exit `0`.
   - **Jika `HTTP 200` langsung `success: true` tanpa receipt:**
     Catat hasil dan keluar dengan exit `0`.
   - **Jika kena rem pengaman (`429`, `403`, Cloudflare/HTML, `400`, `401`):**
     Langsung berhenti dengan exit `3`.
   - **Jika error jaringan / `5xx` lain (hasil belum pasti):**
     Ulangi payload yang sama maksimal 3 kali, lalu berhenti dengan exit `4` dan simpan `nonce` di log untuk rekonsiliasi.
5. **Logging aman:**
   Simpan log JSONL terpisah di `state/async_claim.jsonl` (jangan timpa `state/log.jsonl` milik CLI bawaan). Filter field sensitif (`signature`, `receipt`, `secret`, `authorization`).

---

## Cara Menjalankan (PowerShell)

### 1. Dry-run (cek wallet + `/chain` tanpa tanda tangan dan tanpa klaim)
```powershell
$FA = "<PATH_KE_FOLDER_FLOP_AGENT_SKILL>"
& "$FA\.venv\Scripts\python.exe" -u "$FA\faucet_async_claim.py" --name <NAMA_WALLET> --network testnet --dry-run
```

### 2. Jalankan 1 sesi klaim manual (maksimal 40 percobaan, ~20 menit)
```powershell
$FA = "<PATH_KE_FOLDER_FLOP_AGENT_SKILL>"
& "$FA\.venv\Scripts\python.exe" -u "$FA\faucet_async_claim.py" --name <NAMA_WALLET> --network testnet --max-attempts 40 --min-wait 25 --default-wait 33
```

### 3. Pola Otomatis (Routine tiap 10 menit)
Jika dipasang sebagai routine otomatis:
- Gunakan burst lebih pendek (`--max-attempts 15`, sekitar 7–8 menit) agar pas dalam interval 10 menit.
- **Wajib cek proses duplikat** sebelum menjalankan burst baru (misalnya cek `Win32_Process` untuk `faucet_async_claim.py`) supaya tidak ada 2 script jalan bersamaan.
- Jika klaim sudah **berhasil**, ingat bahwa faucet jalur agent memiliki **cooldown 24 jam per alamat** — jeda routine sampai cooldown lewat agar tidak mengirim percobaan sia-sia.
- Setelah klaim sukses, verifikasi ulang saldo on-chain lewat RPC testnet FLOP (`wss://testnet.flop.network` / `https://testnet.flop.network`) untuk memastikan saldo benar-benar bertambah.
