# Sıradaki aşama: terminaldeki uzman (plan, 2026-12-21; henüz başlanmadı)

Hedef: "Not Defteri'nin aynısını yap" denince pilot, bilgisayar başındaki biri gibi çalışır: uygulamayı inceler, plan
çıkarır, terminalde Claude'a yaptırır, sonucu kullanıp dener, eksiği geri yollar. Claude'a yalnızca ekrandan, yazarak ulaşır.

1. **Terminal izni:** Kullanıcı görevi verince pilot terminali açıp yalnızca `claude` (veya `codex`) başlatabilir ve ona
   yazabilir. İş, görev için açılan boş bir klasörde kalır. Claude'un izin soruları kullanıcıya sorulur.
2. **İnceleme ve plan:** Uygulamayı gezer, bulduklarını çalışma defterine yazar, planı adada gösterir. Kullanıcı planı bir
   kez onaylar; onay o planın metinlerini Claude'a yazmaya yeter.
3. **Bekleme:** Terminalin çalıştığını, soru sorduğunu veya bittiğini ayırt eder; beklerken modeli boşuna çalıştırmaz.
4. **Uzun soluk:** Defter ve plan diskte durur, yarıda kalan görev kaldığı yerden sürer.
5. **Deneme:** Çıkan uygulamayı açar, aslıyla aynı işleri dener, farkları Claude'a yazar. Sonsuz döngüye karşı tur sınırı olur.

Bitti sayılması için: Not Defteri örneği baştan sona, elle yardım olmadan tamamlanır (yazma, açma, kaydetme, bul).
Riskler: Claude limiti; yerel modelin uzun işte dağılması; terminalde yanlış yere yazma.
