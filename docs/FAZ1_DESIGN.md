# LocalDive — Faz 1 Tasarımı (taslak, onay bekliyor)

## Amaç
"Hey LocalDive, …" dediğinde üstteki çubuk iner, söylediklerin canlı yazılır, plan ve adımlar görünür, ajan işi yapar; riskli adımda çubukta onay ister. Hepsi yerel, sürekli açık ve hızlı.

## Başarı ölçütü
- Sesle verilen 6 görevden en az 5'i başarıyla biter: YouTube "lofi müzik", YouTube "the last of us gameplay" + en üstteki video, Gmail taslağı (gönderilmeden), Spotify uygulamasında arama + çal, Not Defteri'ne söylenen metni yazma, gizli sekmede site açma.
- Sözün bitmesinden ilk harekete < 2 sn; adım başına ~1 sn.
- Fareye elin çarpınca hiçbir şey durmaz; yalnızca Esc-Esc ve tepsi menüsü durdurur.

## Bileşenler
1. **Çekirdek servis (Python, sürekli açık)**
   - llama-server açılışta yüklenir ve açık kalır (GPU'yu meşgul etmesi kabul edildi; prompt önbelleği korunur). Varsayılan model **Qwen3-VL 8B** (plan + uygulama); ayarlardan **GUI-Owl 4B hızlı mod**.
   - Whisper large-v3-turbo GPU'da (fp16; int8 bu kartta çalışmıyor), açık kalır.
   - Uyandırma: "hey LocalDive" — önce Whisper + bulanık eşleşme (şu anki), ardından openWakeWord ile eğitilmiş küçük model (CPU).
   - Arayüzle yerel WebSocket üzerinden konuşur.
2. **Ajan**
   - `mini_agent.py`'den taşınır: alt görevlere bölme, ekran değişti/değişmedi geri bildirimi, döngü engeli, yazmadan önce alana tıklama, otomatik Enter.
   - Uygulama sınırı yok: masaüstü uygulamaları + tarayıcı. Başlangıç ekranı ne ise oradan başlar (Chrome açmaz).
   - Odaklı pencerenin UI Automation öğe listesi istemle birlikte verilir (Faz 2'den öne alındı: isabeti ve hızı artırır).
3. **Güvenlik**
   - Yazılan metin: senin söylediklerin serbest; modelin ürettiği metin çubukta gösterilir, "yaz" onayı ister.
   - Gönder / sil / öde / paylaş / sistem iletişim kutusu "Tamam" → çubukta onay kartı (Onayla / İptal, geri sayım).
   - Esc-Esc ve tepsi "Durdur" her zaman çalışır. Fare hareketi durdurmaz.
   - Bilgi gerektiren isteklerde model önce webde arar; kendi bilgisini kullanırsa bunu belirtir.
4. **Arayüz** (`design\06-ust-ada`)
   - PySide6 + QtWebEngine: tasarımın HTML/CSS/JS'i aynen kullanılır, saydam, kenarlıksız, her zaman üstte, üst ortada; ekran yakalamasından hariç (WDA_EXCLUDEFROMCAPTURE) → model kendi arayüzünü görmez.
   - Tam ekran, tıklamayı geçiren katman: hedef halkası + ajan imleci.
   - Tepsi ikonu (durumlara göre değişir) + büyük menü: Durdur, Duraklat, durum, model/gecikme/GPU, Öğrendiklerim, Ayarlar, Mikrofon, Başlangıçta çalıştır, Çıkış.
   - Davranış tasarımdaki gibi: yazınca/tıklayınca büyür, konuşurken/çalışırken mini, 10 sn boşta gizlenir, "LocalDive" deyince iner; "Dinliyor" yerine canlı metin.
5. **Öğrenme (A + B, benim önerim)**
   - Her görev kaydedilir (ekranlar, adımlar, sonuç). Görev bitince hata→düzeltme çiftleri çıkarılır (değişmeyen ekran, tekrar, engel, Esc, geri tuşu, "hayır şunu yap").
   - Yerel model kısa ders yazar ("YouTube: adres yazınca yüklenmeyi bekle"); uygulama/site/görev etiketiyle saklanır, ilgili görevde isteme eklenir.
   - Yeni ders "deneme" durumunda başlar; ders eklenmiş ve eklenmemiş çalıştırmaların adım/başarı sonuçları karşılaştırılır, kötüleştiren ders geri alınır veya yeniden yazılır. Sürümlüdür.
   - Sık başarılı yollar "tarif" olur (site aç = Ctrl+L, adres, Enter); başarısız olursa geçersiz sayılır.
   - Yukarıdaki 6 görev **regresyon seti** olur; her değişiklikten sonra çalışır, kötüleşen değişiklik devreye girmez.
   - Model eğitimi (LoRA) sonraki faz.

## Dil ve teknoloji
Python (PySide6, llama.cpp sunucusu, faster-whisper, sounddevice, ctypes/UIA). Rust/C++ şimdilik gerekmiyor; gecikme sorun olursa ekran yakalama ve girdi kısmı sonradan taşınabilir.

## İş bölümü (Codex, limit 16:22'de sıfırlanınca)
Birbirinden bağımsız üç paralel iş: (1) çekirdek servis + ajan taşıma, (2) arayüz uygulaması + tepsi, (3) öğrenme deposu + regresyon koşucusu. Ardından birleştirme ve canlı test benim tarafımdan.
