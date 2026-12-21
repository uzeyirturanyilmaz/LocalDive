# LocalDive kurulumu

Windows 11, Windows PowerShell 5.1, Git, GitHub CLI ve Tailscale kullanın. GitHub'da özel depoya erişimi olan hesapla `gh auth login` çalıştırın. Tailscale'de iki bilgisayarda da aynı hesapla oturum açın. İstemci için mikrofon, `host` ve `local` rolleri için CUDA 13.5 ile uyumlu sürücüsü olan NVIDIA GPU ve modeller için boş disk alanı gerekir.

## İstemci

Eksik araçlar varsa önce bunları kurun, sonra Tailscale'i açıp ana bilgisayarla aynı hesaba girin:

```powershell
winget install --id Git.Git -e
winget install --id GitHub.cli -e
winget install --id Tailscale.Tailscale -e
```

Yeni bir PowerShell penceresinde (LocalDive kurulumu yönetici yetkisi istemez, OneDrive dışındaki bir klasör seçin):

```powershell
gh auth login
gh auth setup-git
gh repo clone uzeyirturanyilmaz/LocalDive LocalDive
if ($LASTEXITCODE -ne 0) { throw 'Depo klonlanamadı.' }
Set-Location -LiteralPath .\LocalDive
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\install.ps1 -Role client
```

Kurulum, depoya özel uv ve Python 3.11 ortamını hazırlar, paketleri kurar, model sunucusunu arar ve masaüstü kısayolunu oluşturur. Sunucunun Tailscale adresini biliyorsanız `-ServerUrl 'http://ana-pc.tailnet.ts.net:8770'` ekleyin. Masaüstü kısayolunu atlamak için `-NoShortcut` kullanın.

## Ana bilgisayar veya tek bilgisayar

Ana bilgisayarda aynı kurulum komutunu `-Role host` ile çalıştırın. Kurulum modelleri indirir, oturum açılışında model sunucusunu başlatacak bir kısayol ekler ve sunucuyu Tailscale Serve üzerinden açar. Tek bilgisayarda çalışmak için `-Role local` kullanın. Ana bilgisayar kurulumunu kaldırmak için o bilgisayarda `scripts\uninstall-host.ps1` çalıştırın.

## Doğrulama ve güncelleme

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\doctor.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\update.ps1
```

- Sunucu bulunamazsa her iki Tailscale oturumunu, ana bilgisayarın açık olduğunu ve orada `doctor.ps1` çıktısını kontrol edin. Ardından kurulumun yazdığı komutu tekrar çalıştırın veya adresi `-ServerUrl` ile verin.
- Modeller ilk isteğe kadar boşta kalabilir. Model hatası görürseniz ana bilgisayardaki `logs` klasörünü, NVIDIA sürücüsünü ve model dosyalarını kontrol edin.
- Aktarmalı Tailscale bağlantısı gecikmeyi artırabilir. `doctor.ps1` bağlantı türünü ve beş `/health` ölçümünü gösterir.
- Mikrofon bulunmazsa Windows ses giriş aygıtı ve masaüstü uygulamalarının mikrofon erişimini kontrol edin.
- Güncellemeden önce çalışma ağacındaki değişiklikleri commit edin veya `git stash` ile saklayın.

## Geliştirme

Kendi dalınızı açın ve cihazın rolüne uygun kurulum komutuna `-Dev` ekleyin.

```powershell
git config user.name uzeyirturanyilmaz
git config user.email 143080306+uzeyirturanyilmaz@users.noreply.github.com
git switch -c gelistirme/aciklama
.venv\Scripts\python.exe -m pytest -m "not gpu and not desktop" -q
```

Yalnızca kullanıcı istediğinde, kullanıcının Git kimliğiyle commit oluşturun. AI atfı ve co-author trailer eklemeyin. Makineye özel ayarları, günlükleri, verileri veya model dosyalarını Git'e eklemeyin.
