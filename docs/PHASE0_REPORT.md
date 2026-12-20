# LocalDive — Faz 0 Raporu (20.12.2026)

## Özet
Yerel araç zinciri kuruldu, 4 aday görsel model indirildi ve RTX 5070 üzerinde hız + tıklama isabeti ölçüldü.
**Seçim: GUI-Owl 1.5 4B (varsayılan)**, gerektiğinde **GUI-Owl 1.5 8B (hassas mod)**.

## Kurulanlar (hepsi bu klasörde)
| Bileşen | Sürüm / Not | Yer |
|---|---|---|
| llama.cpp (llama-server, CUDA 13.5) | b13533 — RTX 5070'i CUDA0 olarak görüyor | `tools\llama.cpp\` |
| uv | 0.14.0 | `tools\uv\` |
| Python ortamı | 3.11, numpy, pillow, requests, mss, dxcam, psutil, nvidia-ml-py, huggingface_hub | `.venv\` |
| Offline dokümanlar | llama-server README, multimodal, model kartları | `tools\docs\`, `models\*\MODEL_CARD.md` |
| Kurulum scriptleri | `tools\setup_phase0.ps1`, `tools\download_models.ps1` | `tools\` |

Disk: models 20,3 GB · tools 1,6 GB (indirilen zip'ler `tools\dl\` ~0,65 GB, silinebilir) · .venv 0,1 GB.
Not: Codex'in sandbox'ı "ü" içeren yolu açamadığı için `C:\Users\uzeyi\ld` adında bir **junction** (kısayol, yer kaplamaz) oluşturuldu.

## Modeller (Q4_K_M + mmproj F16, sha256 doğrulandı)
- `models\gui-owl-1.5-4b` — mradermacher/GUI-Owl-1.5-4B-Instruct-GGUF (3,2 GB)
- `models\gui-owl-1.5-8b` — mradermacher/GUI-Owl-1.5-8B-Instruct-GGUF (5,9 GB)
- `models\qwen3-vl-8b` — Qwen/Qwen3-VL-8B-Instruct-GGUF (5,9 GB)
- `models\ui-tars-1.5-7b` — mradermacher/UI-TARS-1.5-7B-GGUF (5,8 GB)

## Ölçüm sonuçları
Test: 3 sentetik Windows ekranı (ayarlar, dosya gezgini, e-posta), 27 hedef (yarısı Türkçe etiket, bazıları ikon boyutunda), her hedefe "şuna tıkla" komutu. Kaynak: `bench\results\phase0\summary.md`.

| Model | Çözünürlük | İsabet | İlk kare (soğuk) | Aynı karede sonraki soru (sıcak) | GPU tepe |
|---|---|---|---|---|---|
| **GUI-Owl 1.5 4B** | 1280×720 | **%92,6** | **0,47 sn** | **0,11 sn** | **8,3 GB** |
| GUI-Owl 1.5 4B | 1920×1080 | %92,6 | 0,85 sn | 0,12 sn | 8,3 GB |
| GUI-Owl 1.5 8B | 1280×720 | %88,9 | 0,60 sn | 0,14 sn | 11,1 GB |
| **GUI-Owl 1.5 8B** | 1920×1080 | **%96,3** | 1,19 sn | 0,16 sn | 11,1 GB |
| Qwen3-VL 8B | 1280×720 | %88,9 | 0,56 sn | 0,14 sn | 11,2 GB |
| Qwen3-VL 8B | 1920×1080 | %92,6 | 1,15 sn | 0,16 sn | 11,2 GB |
| UI-TARS 1.5 7B* | 1280×720 | %85,2* | 0,68 sn | 0,13 sn | 9,6 GB |

\* UI-TARS ilk çalıştırmada %3,7 çıktı: model koordinatı yalın `(x,y)` verdi ve test scripti bunu okuyamadı. Ham çıktılar elle yeniden puanlandı (720p'de gönderilen görüntünün piksel koordinatı): %85,2. 1080p'de llama.cpp görüntüyü ~1708×960'a küçültüyor; bu eşleme tahmini. Script düzeltmesi Faz 1'e not edildi.
GPU değerlerine masaüstünün kullandığı ~1,3 GB dahil.

## Çıkarımlar
- **Hız hedefi tutuyor:** 720p'de işlem başına ~0,5 sn (soğuk), önbellekle ~0,1 sn. Roadmap'teki "<1 sn/işlem" hedefi daha Faz 0'da karşılandı.
- **4B, 8B kadar isabetli ve çok daha hafif:** 8,3 GB ile ses tanıma (Whisper ~1,5 GB) için yer bırakıyor. 8B'ler 11 GB'ye dayandığı için sesle birlikte sığmaz.
- **Önbellek (KV cache) çalışıyor:** aynı ekranda ikinci soru 4–5 kat daha hızlı. Faz 4'teki "yarı akışlı" tasarım için doğru zemin.
- **Uyarı:** Sentetik ekranlar gerçek uygulamalardan sade. Gerçek dünyada isabet daha düşük olacak; Faz 1'deki gerçek görevler bunu ölçecek.

## Ekran üstü arayüz (Faz 1'e eklendi)
5 tasarım yönü denendi (`design\01..05`), kullanıcı geri bildirimiyle **`design\06-ust-ada`** seçildi:
üst ortada Skydive esintili ince çubuk; yazınca/tıklayınca büyür, konuşurken/çalışırken ~4 sn sonra mini olur; 10 sn boşta kalınca yukarı kayıp gizlenir; "LocalDive" deyince iner ve dinler (kelimeler gelince "Dinliyor" yerine canlı metin); durdurma, durum, model/GPU bilgisi ve ayarlar **sistem tepsisi menüsünde**; tepsi ikonu duruma göre değişir; Apple tarzı yaylanmalı animasyonlar.

## Codex kullanımı
Kurulum ve indirmeler Codex sandbox'ında ağ olmadığı için doğrudan çalıştırıldı; kod, test düzeneği ve tasarımlar Codex'te yapıldı (luna: test düzeneği, astra: tasarımlar). 5 saatlik Codex limiti %6 → %80 (çoğu 6 tasarım + inceleme turu), haftalık %8 → %20.
