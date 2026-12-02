Hotspot Monitor - macOS
========================
1) ثبّت Python 3 من python.org (يحتوي Tk جاهزاً):  https://www.python.org/downloads/macos/
2) فك الضغط، ثم:
   - للتشغيل مباشرة: انقر مرتين على run_mac.command
   - لعمل تطبيق HotspotMonitor.app: انقر مرتين على build_mac.command (يحتاج إنترنت مرة واحدة)
   إذا ظهر "غير مسموح": كليك يمين على الملف > Open > Open.
   أو من Terminal:  chmod +x run_mac.command build_mac.command
3) الإعدادات تُحفظ في مجلد المستخدم (~/.hotspot_monitor.json).

ملاحظات ماك:
* PDF للكروت والتقرير يحتاج Google Chrome أو Microsoft Edge. بدونهما استخدم «فتح/طباعة» ثم: طباعة > حفظ PDF.
* VPN: النوع الأول يستخدم scutil مع اتصال VPN مُعرَّف في إعدادات النظام > VPN (اكتب اسمه). WireGuard/OpenVPN يحتاجان
  wg-quick / openvpn مثبتين (brew) وصلاحيات sudo، والأفضل استخدام التطبيق الرسمي يدوياً.
* بايثون النظام القديم (Xcode) يأتي بـ Tk 8.5 وقد يظهر بشكل رديء؛ استخدم نسخة python.org.
* الخطوط الافتراضية: Helvetica Neue / Menlo. للعربية في الكروت اختر Arial أو Geeza Pro من إعدادات التصميم.
