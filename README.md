# LocalDive

LocalDive, Windows 11 için sesle çalışan bir masaüstü asistanı. Ekranı okuyabilir, uygulamalarda işlem yapabilir ve riskli adımlarda onay ister.

```text
+-------------------------+       Tailscale       +---------------------+
| Istemci PC              |<--------------------->| Ana PC (NVIDIA GPU) |
| Mikrofon, arayuz, ajan  |   Ekran ve ses,       | Gorsel model,       |
| Tiklama ve klavye       |   model yanitlari    | Whisper             |
+-------------------------+                       +---------------------+
```

- `Hey LocalDive` deyip komutunuzu söyleyin.
- Durdurmak için bir saniye içinde iki kez Esc tuşuna basın, tepsiden **Durdur** seçeneğini seçin veya `LocalDive dur` deyin.
- Tepsi simgesinden durum, model ve mikrofon ayarlarını açabilirsiniz.

[Kurulum ve geliştirme](INSTALL.md)

İki bilgisayarlı kullanımda model için gereken ekran görüntüleri ve konuşma parçaları yalnızca kendi bilgisayarlarınız arasında Tailscale üzerinden gider. Konuşma kayıtları, kaydeden bilgisayardaki `logs/utterances` klasöründe kalır.
