# YTAgent

Agen AI untuk **memproduksi konten YouTube secara terjadwal** dan **mengubah / menduplikasi konten channel milik sendiri**.

Agen ini bekerja di atas YouTube Data API v3 dengan OAuth channel yang kamu miliki. Semua aksi
(draft metadata, upload, jadwal tayang, update metadata, duplikasi ke channel kedua, potongan
Shorts) bisa dijalankan lewat CLI atau lewat perintah bahasa alami ke agent.

## Fitur

| Fitur | Perintah |
| --- | --- |
| Kalender konten berulang (mis. 3 video/minggu) | `plan` |
| Draft judul, deskripsi, tag otomatis (LLM, ada fallback offline) | `draft`, `tick` |
| Upload + jadwal tayang otomatis (`publishAt`) | `attach`, `tick` |
| Pantau video yang sudah tayang | `tick --watch` |
| Ubah judul/deskripsi/tag/privacy video sendiri | `update` |
| Jadwalkan ulang video | `schedule` |
| Duplikasi video ke channel lain yang kamu miliki | `duplicate` |
| Video → prompt → video dari konten sendiri/berlisensi | `mimic` |
| Playbook, linter judul, hook scorer, chapters, retention | `skill` / `voice` |
| Rencana potongan Shorts + perintah ffmpeg | `shorts` |
| Agent bahasa alami yang memakai semua tool di atas | `agent` |
| Studio web: dashboard, kalender, video, skill, mimic, chat | `serve` |

## Arsitektur

```
            ┌────────────┐        ┌──────────────┐
  CLI/Agent │  planner   │───────▶│  SQLite      │
            │  (LLM)     │        │  slots/audit │
            └────┬───────┘        └──────┬───────┘
                 │                       │
                 ▼                       ▼
            ┌──────────────────────────────────┐
            │  scheduler.tick()                │
            │  planned → drafted → scheduled   │
            │          → published / failed    │
            └──────────────┬───────────────────┘
                           ▼
            ┌──────────────────────────────────┐
            │  YouTubeClient (Data API v3)     │
            │  ownership check + quota guard   │
            └──────────────────────────────────┘
```

- `ytagent/planner.py` — membuat slot kalender dan draft metadata (LLM OpenAI-compatible,
  fallback template kalau LLM tidak tersedia).
- `ytagent/scheduler.py` — mesin status: draft slot yang jatuh tempo, upload file yang
  dilampirkan, lalu verifikasi video sudah `public`.
- `ytagent/youtube.py` — wrapper API dengan pemeriksaan kepemilikan video dan penghitung kuota.
- `ytagent/repurpose.py` — tulis ulang metadata, duplikasi antar channel, rencana Shorts.
- `ytagent/skills.py` — memuat `SKILL.md` sebagai playbook dan menjalankan tool stdlib dari
  skill pack (hook scorer, title linter, chapters, retention, edit list, viral outliers).
- `ytagent/mimic.py` — analisis frame (vision LLM) → scene brief → prompt → video baru,
  dengan pemeriksaan hak pakai dan adapter provider video (Replicate).
- `ytagent/tools.py` + `ytagent/agent.py` — tool registry dan loop tool-calling LLM.
- `ytagent/runtime.py` — builder bersama untuk planner, scheduler, mimic, dan extra tools
  (dipakai CLI maupun web).
- `ytagent/web.py` + `ytagent/static/` — FastAPI + UI vanilla (tanpa build step).
- `ytagent/db.py` — state store (slot, audit log, kuota harian).

## Persiapan Google Cloud

1. Buka [Google Cloud Console](https://console.cloud.google.com/) dan buat project baru.
2. **APIs & Services → Library** → aktifkan **YouTube Data API v3**.
3. **OAuth consent screen** → pilih *External* → isi nama aplikasi → tambahkan email channel
   kamu sebagai **Test user**.
4. **Credentials → Create credentials → OAuth client ID → Desktop app** → download JSON.
5. Simpan file tersebut sebagai `client_secret.json` di root proyek (sudah di-`.gitignore`).

> Selama app masih berstatus *Testing*, refresh token berlaku 7 hari. Untuk pemakaian rutin,
> publish app atau ulangi `auth` saat token kedaluwarsa.

## Instalasi

```bash
python -m pip install -e .
cp .env.example .env
# edit .env: isi YTAGENT_LLM_API_KEY (opsional, untuk draft & agent)
```

Verifikasi:

```bash
python -m ytagent --help
python -m pytest -q
```

## Otentikasi channel

```bash
python -m ytagent auth --account main      # channel utama
python -m ytagent auth --account shorts    # channel kedua (untuk duplikasi)
python -m ytagent accounts
```

Token disimpan di `tokens/<account>.json` dengan permission `600`.

## Alur kerja harian

### 1. Buat kalender konten

```bash
python -m ytagent plan \
  --topics "cara menyeduh kopi,review grinder,resep latte" \
  --start 2026-12-10 --days 30 --per-week 3 --time 09:00 --account main
```

### 2. Siapkan metadata

```bash
python -m ytagent list                     # lihat slot
python -m ytagent draft 1                  # judul/deskripsi/tag untuk slot 1
python -m ytagent draft 1 --force          # tulis ulang
```

### 3. Lampirkan file master dan biarkan scheduler upload

```bash
python -m ytagent attach 1 --file ./master/kopi-ep01.mp4
python -m ytagent tick                     # upload private + set publishAt
python -m ytagent tick --watch --interval 600
```

`tick` memproses slot yang jatuh tempo:

1. `planned` → dibuatkan draft metadata (`drafted`).
2. `drafted` + ada file → di-upload sebagai `private` lalu dijadwalkan (`scheduled`).
3. `scheduled` + sudah lewat jam tayang → dicek, menjadi `published` bila sudah `public`.
4. Error disimpan di kolom `error` dengan status `failed`; perbaiki lalu `retry <slot_id>`.

### 4. Ubah konten yang sudah ada

```bash
python -m ytagent videos --account main
python -m ytagent update VIDEO_ID --title "Judul baru" --tags "kopi,latte"
python -m ytagent update VIDEO_ID --description-file ./desc.txt --privacy unlisted
python -m ytagent schedule VIDEO_ID --at 2026-12-20T10:00:00+07:00
```

### 5. Duplikasi ke channel lain

```bash
python -m ytagent duplicate VIDEO_ID \
  --file ./master/kopi-ep01.mp4 \
  --to shorts \
  --at 2026-12-21T19:00:00+07:00 \
  --rewrite
```

`--rewrite` meminta LLM menulis ulang judul/deskripsi/tag agar tidak identik.

### 6. Rencana Shorts

```bash
python -m ytagent shorts VIDEO_ID --file ./master/kopi-ep01.mp4 --clip-seconds 45
```

Perintah `ffmpeg` yang dihasilkan bisa langsung dijalankan (butuh `ffmpeg` terpasang).

### 7. Video → prompt → video (konten sendiri / berlisensi)

Menganalisis video sumber, membuat *scene brief*, lalu menghasilkan video **baru** dari brief
tersebut. Frame, audio, dan elemen visual sumber tidak disalin.

```bash
# verifikasi kepemilikan lewat ID video di channel Anda
python -m ytagent mimic --file ./master/ep01.mp4 --video-id VIDEO_ID \
  --variations 2 --duration 8 --attach-slot 4

# attestasi kepemilikan atau lisensi
python -m ytagent mimic --file ./master/ep01.mp4 --rights own --variations 1
python -m ytagent mimic --file ./footage.mp4 --rights licensed \
  --license-ref "Kontrak #123 / lisensi Envato" --variations 1

# tanpa API video: simpan prompt saja
python -m ytagent mimic --file ./master/ep01.mp4 --rights own --dry-run
```

- Analisis frame memakai LLM vision (`YTAGENT_LLM_API_KEY`). Untuk melewati analisis,
  berikan `--brief brief.json`.
- Rendering memakai Replicate (`YTAGENT_VIDEO_PROVIDER`, `YTAGENT_VIDEO_MODEL`,
  `YTAGENT_VIDEO_API_KEY`). Tanpa API key, perintah otomatis berjalan sebagai dry-run.
- `--attach-slot N` memasang hasil pertama ke slot kalender dan langsung membuat draft metadata.
- Butuh `ffmpeg`. Jika belum ada: `pip install imageio-ffmpeg`.
- Agent juga punya tool `mimic_video` dengan guardrail yang sama.

### 8. Skill pack YouTube (11 skill, sudah terpasang)

Workspace ini membawa [youtube-agent-skill](https://github.com/Jakeschincariol/youtube-agent-skill)
(MIT) di `.agents/skills/`. Draft metadata otomatis memakai playbook `yt-script`, `yt-package`,
dan `yt-seo`, lalu **judul hasil draft di-lint** dengan aturan `yt-package` (60/40 karakter,
angka, duplikasi thumbnail).

```bash
python -m ytagent skill list
python -m ytagent skill show yt-script
python -m ytagent skill run yt-package title.py --title "47 Coffee Grinders Tested" --thumb "GRINDER TEST"
python -m ytagent skill run yt-script hookscore.py --hook "97% of creators quit before video 30"
python -m ytagent skill run yt-retention retention.py retention.csv --duration 600

# profil suara channel, dibaca setiap kali drafting
python -m ytagent voice --init
python -m ytagent voice
```

Agent mendapat tool tambahan: `score_hook`, `lint_packaging`, `make_chapters`, `make_edit_list`,
`read_retention`, `find_viral_outliers`, dan `read_skill` untuk membaca playbook penuh.

### 9. Agent bahasa alami

```bash
python -m ytagent agent "buat kalender 3 video per minggu selama sebulan tentang kopi"
python -m ytagent agent "video mana yang masih private? jadwalkan ke minggu depan"
python -m ytagent agent "duplikasi video vid001 ke channel shorts dengan metadata baru"
```

Agent memakai tool yang sama dengan CLI, jadi setiap aksi tetap tercatat di `actions`.

### 10. Studio web

```bash
pip install -e '.[web]'
python -m ytagent serve --host 127.0.0.1 --port 8000
# buka http://127.0.0.1:8000
```

Tujuh tab:

| Tab | Isi |
| --- | --- |
| Dashboard | hitungan slot per status, kuota harian, slot berikutnya, audit log |
| Kalender | tabel slot, buat kalender, draft, attach file master, retry, jalankan scheduler |
| Video | daftar video channel, edit metadata, jadwalkan tayang |
| Skill pack | 11 playbook, hook scorer, title + thumbnail linter |
| Studio | form video → prompt → video (dry-run atau render) |
| Agent | chat dengan tool trace |
| Pengaturan | isi API key LLM, tes koneksi, tempel client_secret.json, atur public URL, hubungkan Google |

API-nya JSON biasa (`/api/overview`, `/api/slots`, `/api/videos`, `/api/skills`,
`/api/mimic`, `/api/agent`, `/api/settings`, …); dokumentasi interaktif di `/api/docs`.

#### Mengisi kredensial tanpa edit manual

Buka **Pengaturan**:

1. **LLM** — tiga langkah:
   1. pilih provider (OpenRouter, Groq, OpenAI, atau Ollama lokal);
   2. tempel API key — tautan "Buat key" langsung ke halaman key provider;
   3. **Simpan & tes koneksi**. Tes dijalankan dulu; kalau lolos, key ditulis ke `.env`
      (mode `0600`) dan langsung aktif tanpa restart.

   | Provider | Cocok untuk | Catatan |
   | --- | --- | --- |
   | Groq | mulai cepat, gratis | daftar di `console.groq.com/keys` |
   | OpenRouter | banyak model, ada yang gratis | `openrouter.ai/keys` |
   | OpenAI | kualitas terbaik | butuh saldo/billing |
   | Ollama | offline, tanpa key | `ollama serve` + `ollama pull llama3.1` |

   Status di sidebar jujur: merah = belum ada key, kuning = key tersimpan tapi belum lolos
   tes, hijau = terverifikasi. Kalau tes gagal, pesannya diterjemahkan (401 key salah,
   404 model tidak ada, 429 kuota habis, koneksi gagal) dan ada tombol **Pakai Groq (gratis)**.
   Opsi base URL, model, bahasa, dan timezone tetap ada di **Pengaturan lanjutan**.
2. **YouTube** — tiga langkah di panel YouTube:
   1. **Siapkan OAuth client**: tombol langsung ke halaman YouTube Data API, consent
      screen, dan credentials di Google Cloud, plus panduan enam langkah di dalam panel.
      Untuk Studio yang dibuka lewat domain publik, pilih **Web application** dan daftarkan
      URI dari langkah 3 (login kembali otomatis). Untuk Studio lokal, pilih **Desktop app**.
   2. **Masukkan `client_secret.json`**: tarik file ke kotak drop, atau klik **pilih file**.
      File dibaca di browser lalu dikirim sebagai JSON; tidak perlu upload manual. JSON
      minimal `{"client_id": ..., "client_secret": ...}` juga diterima dan dilengkapi
      otomatis.
   3. **Hubungkan dengan Google**: klik tombol, setujui consent. Untuk client Desktop di
      Studio remote, redirect memakai `http://localhost:8000/api/auth/callback`; kalau
      browser tidak bisa membuka alamat itu, copy URL di address bar dan tempel ke
      **Halaman redirect gagal dibuka? Tempel URL-nya di sini**, lalu **Selesaikan**.
      Setelah berhasil, nama channel, ID, dan jumlah video tampil di panel.

   **Public URL** hanya perlu diisi kalau Studio dibuka lewat domain lain; nilai
   `studio.youtube.com/...` ditolak karena itu URL channel, bukan URL Studio.

### Mode API key (tanpa login)

YouTube API key hanya bisa **membaca** data publik (channel, video, statistik, judul,
deskripsi, tag). Upload, ubah metadata, dan penjadwalan di channel tetap memerlukan
OAuth — tidak ada jalur API key untuk menulis.

Yang bisa dilakukan dengan API key:

- simpan key di Pengaturan → YouTube → **Mode API key — tanpa login**
- cari channel lewat URL (`/channel/UC…`, `/@handle`, `/c/nama`) atau ID
- lihat statistik channel dan 12 video terbaru
- klik **Jadikan ide** untuk memasukkan judul video ke kalender sebagai slot baru

Alurnya cocok untuk riset dan perencanaan: API key untuk membaca, LLM untuk menulis
ulang judul/deskripsi/tag, lalu upload manual di YouTube Studio atau login OAuth
kalau ingin upload otomatis.

Tombol **Login dengan YouTube** ada di kanan atas setiap halaman. Setelah berhasil, tombol
menampilkan avatar dan nama channel; klik untuk membuka Pengaturan, dan **Keluar** tersedia
di kartu channel untuk melepas akun. Nama channel di cache `data/channels/` supaya header
tidak memanggil API setiap muat halaman.

Selama LLM atau YouTube belum siap, dashboard menampilkan kartu pengingat dengan tombol
**Atur LLM** dan **Hubungkan YouTube**. Tab Video juga punya tombol hubungkan sendiri, jadi
tidak perlu mencari menu.

Kalau lebih suka terminal, semuanya tetap bisa lewat `.env` dan
`python -m ytagent auth --account main`.

#### Download proyek

Tombol **Download** di kanan atas mengunduh zip proyek (tanpa `.env`, `tokens/`, `data/`,
`.git`, cache, dan database). Versi CLI:

```bash
python -m ytagent export --out data/ytagent-studio.zip
```

Zip dibuat dari working tree saat itu juga, jadi perubahan lokal ikut terbawa.

> **Keamanan:** UI ini tidak punya autentikasi dan bisa mengubah channel serta memakai kuota.
> Default-nya hanya listen di `127.0.0.1`. Jangan bind ke `0.0.0.0` di jaringan publik tanpa
> reverse proxy ber-auth. Preview di sandbox ini dijalankan di `0.0.0.0:12000` hanya untuk demo.

## Menjalankan otomatis

Cron tiap 10 menit:

```cron
*/10 * * * * cd /path/ke/proyek && /usr/bin/python -m ytagent tick >> data/tick.log 2>&1
```

Atau jalankan daemon di dalam proses:

```bash
python -m ytagent tick --watch --interval 600
```

## Status slot

| Status | Arti |
| --- | --- |
| `planned` | Slot kalender, metadata belum dibuat |
| `drafted` | Judul/deskripsi/tag siap |
| `uploading` | Sedang di-upload |
| `scheduled` | Video private dengan `publishAt` |
| `published` | Video sudah `public` |
| `failed` | Gagal; lihat kolom `error`, perbaiki lalu `retry` |

## Kepatuhan dan batasan

### Yang sengaja tidak didukung

- Mengunduh video dari channel lain (tidak ada yt-dlp/scraper) lalu meng-upload ulang.
- Menyalin frame, audio, atau elemen visual video sumber secara identik.
- Menghapus watermark atau memalsukan identitas/kepemilikan.

Untuk memakai footage pihak lain, kamu harus punya izin/lisensi tertulis dan
mencantumkannya lewat `--rights licensed --license-ref "..."`.


- **Hanya konten milik sendiri.** Setiap operasi tulis memeriksa `channelId` video terhadap
  channel yang terautentikasi. Video channel lain ditolak (`OwnershipError`).
- **API YouTube tidak bisa mengunduh video.** Karena itu `duplicate` mewajibkan file master
  lokal. Proyek ini tidak memakai scraper/yt-dlp dan tidak dimaksudkan untuk menyalin konten
  pihak lain.
- **Duplikasi = re-upload ke channel yang kamu miliki**, bukan mengambil video orang lain.
- **Publikasi bersifat final secara praktis.** Default semua upload `private`; jadwal tayang
  harus di masa depan.
- **Kuota:** 10.000 unit/hari. Upload = 1.600 unit (≈6 upload/hari), update = 50, list = 1.
  Kuota dihitung lokal dan permintaan ditolak sebelum melewati batas, tetapi tetap bisa
  berbeda dari kuota sebenarnya bila ada tool lain di project yang sama.

## Troubleshooting

| Gejala | Solusi |
| --- | --- |
| `no token for account 'main'` | jalankan `python -m ytagent auth --account main` |
| `invalid_grant` / token mati | ulangi `auth` (app Testing hanya 7 hari) |
| `quota exhausted for today` | tunggu reset harian atau ajukan kuota tambahan |
| `belongs to channel UC...` | pakai `--account` yang benar |
| `source file not found` | export master dari YouTube Studio, isi `--file` |
| `set YTAGENT_LLM_API_KEY` | isi API key di `.env`, atau pakai CLI tanpa `agent` (fallback template tetap jalan) |
| `ffmpeg not found` | `pip install imageio-ffmpeg` |
| `mimic` hanya menghasilkan `.prompt.txt` | isi `YTAGENT_VIDEO_API_KEY`, atau memang sedang `--dry-run` |
| `No module named 'fastapi'` / `uvicorn` | `pip install -e '.[web]'` |

## Pengembangan

```bash
python -m pytest -q
python -m ruff check ytagent tests --select F,E,W,I --line-length 110
python -m ruff format ytagent tests --line-length 110
```

Tes berjalan sepenuhnya offline memakai `tests/fakes.py` (fake YouTube service dan fake LLM),
jadi tidak perlu kredensial untuk menguji alur scheduler.
