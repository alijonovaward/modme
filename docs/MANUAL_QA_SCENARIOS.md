# Qo'lda tekshiriladigan test holatlari (manual QA checklist)

Bu fayl — loyihada shu paytgacha (davomat/pul oqimlari bo'yicha) aniqlangan,
muhokama qilingan va qo'lda hisoblab tasdiqlangan BARCHA holatlarning ro'yxati.
Maqsad: keyingi safar "yana tekshir" deyilganda, har safar noldan o'ylab
topish o'rniga, shu ro'yxat bo'yicha ketma-ket (yoki belgilangan bitta band
bo'yicha) qolda hisoblab, dastur chiqargan haqiqiy natija bilan solishtirish.

Har bir band uchun: holat tasvirlangan, qanday ketma-ketlikda qo'lda
qo'yiladi (API chaqiruvlari shaklida), qolda hisoblangan KUTILGAN natija va
hozircha holat (✅ tasdiqlangan / 🐛 xato topilib tuzatilgan).

---

## 0. Asosiy formulalar (hisoblash uchun tayanch)

- `lesson_price` = guruhning dars narxi (lesson yaratilgan paytda muzlatiladi).
- `teacher_percentage` = o'qituvchining ulushi (%), masalan 40%.
- Darsga "keldi"/"sababsiz" belgilansa: `student.balance -= lesson_price`
  (balans manfiyga tushishi mumkin). Shu summadan qancha qismi **real**
  mavjud bo'lsa (balans manfiyga TUSHISHIDAN OLDINGI musbat qoldiq), o'sha
  qism `collected_amount` bo'ladi; qolgani `PendingCharge` (qarz) sifatida
  yoziladi.
- O'qituvchi FAQAT `collected_amount`ning ulushiga (`collected_amount *
  teacher_percentage / 100`) kredit qilinadi — darhol, hech qanday kechikishsiz.
- Reversal (keldi→kelmadi/sababli): `student.balance`ga ENG SO'NGGI chiqim
  (har doim to'liq `lesson_price`) to'liq qaytariladi. O'qituvchidan ESA faqat
  shu epizod uchun haqiqatan kreditlangan summa (bir yoki bir necha marta
  bo'lgan bo'lsa — hammasi) qaytarib olinadi. Haqiqatan to'langan
  (`previously_collected`) summa boshqa ochiq `PendingCharge`larga FIFO
  tartibida "supurib" o'tkaziladi (agar mavjud bo'lsa), aks holda talaba
  balansida erkin pul bo'lib qoladi. Pending qarzning qolgan ("hali
  to'lanmagan") qismi reversal'da TO'LIQ kechiriladi (0 bo'ladi), chunki u
  hech qachon real pul bo'lmagan.
- 48 soatlik oyna (`ATTENDANCE_EDIT_WINDOW`): (a) davomat yozuvi YARATILGANDAN
  keyin 48 soat o'tgach, shu YOZUVNI tahrirlab (tuzatib) bo'lmaydi; (b) shu
  darsga bog'liq o'qituvchi daromadi ham shu 48 soat davomida balansda
  ko'rinadi-lekin YECHIB bo'lmaydi (payout cheklanadi).

---

## 1. Davomat/pul — asosiy reversal holatlari

### 1.1 — To'liq balansli holatda keldi→sababli (0% qarz, 100% real pul)
- Talaba balansi yetarli → "keldi" → balans kamayadi, pending=0, teacher
  darhol to'liq kreditlanadi.
- "sababli" ga o'zgartirilsa → balans to'liq qaytadi, teacher to'liq
  klouback qilinadi, pending=0.
- Status: ✅ tasdiqlangan (Test A, oldingi raundlar).

### 1.2 — Balans YO'Q holatda keldi→sababli (0% real pul, 100% qarz)
- Balans 0 → "keldi" → balans -lesson_price, pending=lesson_price (to'liq
  qarz), teacher balansi 0 (hali hech narsa kredit qilinmagan).
- "sababli" → balans 0ga qaytadi, pending=0 (kechiriladi), teacher balansi
  0 (o'zgarmaydi — hech narsa klouback qilinmaydi, chunki hech narsa
  kreditlanmagan edi).
- Status: ✅ tasdiqlangan (Test B).

### 1.3 — QISMAN to'langan holatda keldi→sababli (0% < real < 100%)
- Balans 0 → "keldi" → balans -100,000; pending=100,000; teacher 0.
- Qisman depozit (masalan 40,000) → balans -60,000; pending qoladi 60,000;
  teacher 40%×40,000=16,000 ga kreditlanadi.
- "sababli" → balans -60,000+100,000=**40,000** (to'liq fee qaytadi);
  teacher 16,000-16,000=**0** (faqat haqiqatan kreditlangan qism qaytarib
  olinadi); pending=0 (qolgan 60,000 "qarz" ham kechiriladi, chunki u real
  pul emas edi).
- Status: ✅ tasdiqlangan (2026-12-03 sessiyasida sinaldi, aniq mos keldi).

### 1.4 — Bir necha marta keldi↔sababli almashtirish (3-4 marta)
- Yetarli balansda keldi→sababli→keldi→sababli ketma-ket 3-4 marta
  qaytarilsa — har safar to'liq reversal/recharge bo'ladi, YAKUNIY balans va
  teacher hisobi BOSHLANG'ICH holatga teng bo'lishi kerak (drift bo'lmasligi
  kerak), chunki har bir juft to'liq simmetrik.
- Status: ✅ tasdiqlangan (drift = 0).

### 1.5 — Bir xil statusga ketma-ket 2 marta "tuzatish" yuborilsa (masalan
sababli→sababli, haqiqiy o'zgarish yo'q)
- Hech qanday qo'shimcha reversal/clawback/charge YARATILMASLIGI kerak
  (idempotent no-op) — ya'ni ikkinchi marta bir xil summa ikki marta
  qaytarib olinmasligi/berilmasligi kerak.
- Status: ✅ tasdiqlangan (episode-tracking orqali hal qilingan, eski xato
  edi — screenshotda ikki marta bir xil "Admin yechgan" qatori ko'rinishi
  muammosi, `episode_id` kiritilib tuzatilgan).

### 1.6 — Reversal'dan keyin qayta charge (keldi→sababli→yana keldi)
- Bitta lesson+student juftligi umri davomida bir necha marta charge/reverse
  bo'lishi kerak — ikkinchi marta "keldi" qilinganda YANGI pending charge
  (agar balans yetmasa) to'g'ri yaratilishi kerak, eski (bekor qilingan)
  epizod bilan aralashmasligi kerak.
- Status: ✅ tasdiqlangan (`episode_id` mexanizmi orqali).

### 1.7 — Zanjirli supurish (chained sweep): reversal refundi boshqa dars
qarzini yopadi
- Talabaning 2 xil darsi bor: biri "keldi" (balans yetmay pending qoldi),
  ikkinchisi ham "keldi" bo'lib keyin "sababli" ga o'tkazilsa — ikkinchi
  darsning refundi birinchi darsning OCHIQ pending'ini (FIFO tartibida)
  to'g'ri yopishi, va BIRINCHI darsning o'qituvchisi to'g'ri kreditlanishi
  kerak (ikkinchi darsning o'qituvchisi emas).
- Status: ✅ tasdiqlangan.

### 1.8 — Dars davomida o'qituvchi almashtirilgan bo'lsa, keyin reversal
- Guruhning o'qituvchisi keyinroq almashtirilgan bo'lsa-da, reversal
  klouback ASL (o'shanda haqiqatan kreditlangan) o'qituvchiga tegishi kerak,
  guruhning HOZIRGI o'qituvchisiga emas.
- Status: ✅ tasdiqlangan.

### 1.9 — Zanjirli supurish va qisman to'lov aralashuvi (Qiyin holat)
- Balans 0. Talaba 2 ta darsga qatnashdi (Dars A va Dars B, har biri 100k). `PendingCharge` jami 200k. Dars A ni O'qituvchi A, Dars B ni O'qituvchi B o'tgan.
- Talaba 50k depozit qildi. Dars A qarzi 50k ga tushadi (FIFO — eng oldin ochilgan Dars A birinchi yopiladi), O'qituvchi A 20k kreditlanadi.
- Dars A "sababli"ga o'zgartirildi (Reversal).
- **Haqiqiy natija** (qo'lda sinaldi, 2026-12-03): balans -150k+100k=**-50k** (0 EMAS); Dars A qarzi 0; Dars B qarzi **50k qoldi** (0 EMAS, to'liq yopilmadi); O'qituvchi A: 0 (to'g'ri); O'qituvchi B: **+20k** (40k EMAS).
- **Izoh — bu bandning yuqoridagi dastlabki tasviri (100k to'liq Dars B'ga supurilishi kerak degan qism) XATO ekan**: `_reverse_lesson_fee` boshqa pending charge'larga faqat `previously_collected` (shu epizod uchun HAQIQATAN yig'ilgan real pul — bu yerda 50k) miqdorini supuradi, to'liq refund summasini (100k) emas. Qolgan 50k — hech qachon real pul bo'lmagan, shunchaki kechirilgan "qarz" qismi — boshqa darsning haqiqiy qarzini yopishga ishlatilmaydi (aks holda markazda yo'q pul bilan haqiqiy qarz "yopilgan" bo'lib ko'rinardi). Bu kod xatosi emas — ledger'ning "faqat real pul boshqa qarzni yopadi" tamoyiliga mos, to'g'ri ishlayapti. Band matni shu sababli pastda to'g'rilandi.
- Status: ✅ tasdiqlangan — lekin KUTILGAN natija yuqoridagi "Haqiqiy natija"ga moslashtirilishi kerak, dastlabki tasvirdagi "+40k/to'liq yopiladi" kutish noto'g'ri edi.

### 1.10 — O'qituvchi foizi (percentage) o'zgargandan keyingi Reversal
- O'qituvchi ulushi 40%. Dars o'tildi, talaba balansidan 100k yechildi, O'qituvchi 40k oldi.
- Admin o'qituvchining profilidan ulushni 50% ga o'zgartirdi.
- Shundan so'ng, eski dars "sababli"ga o'zgartirildi.
- Tizim O'qituvchidan yangi 50% (50k) emas, balki aniq o'sha dars uchun **aslida berilgan summa (40k)** ni qaytarib olishi shart. Aks holda o'qituvchi asossiz 10k minusga kirib qoladi.
- Status: ✅ tasdiqlangan (2026-12-03) — teacher balansi reversal'dan keyin aniq 0 ga tushdi (40k klouback, 50k EMAS), chunki klouback shu epizodga tegishli ASL `TeacherTransaction` qatorlari summasidan olinadi, joriy foizdan qayta hisoblanmaydi.

---

## 2. 48-soatlik tahrirlash oynasi / to'lov ushlab turish

### 2.1 — 48 soatdan keyin tuzatishga urinish
- Davomat yozuvi yaratilganidan 48 soat o'tgach, o'sha YOZUVNI
  o'zgartirishga urinilsa — 403 xato bilan rad etiladi (ham bitta-talabali
  PUT, ham ko'p-talabali POST endpointda bir xil).
- Status: ✅ tasdiqlangan, test: `test_attendance_correction.py`.

### 2.2 — 48 soat ICHIDA tuzatish
- Muvaffaqiyatli o'tishi kerak (hech qanday cheklov yo'q).
- Status: ✅ tasdiqlangan.

### 2.3 — O'qituvchi daromadi DARHOL kreditlanadi, faqat YECHISH kechiktiriladi
- Dars o'tilgan zahoti teacher.balance ga qo'shiladi (48 soat kutilmaydi).
  Faqat shu summani YECHISHGA (`/payout`) urinilganda, agar u hali 48 soat
  ichida bo'lsa — rad etiladi.
- Status: ✅ tasdiqlangan.

### 2.4 — Yetarli bo'lmagan "erkin" balansdan yechishga urinish
- Teacher balansi 20,000 bo'lsin, shundan 16,000 so'nggi 48 soat ichidagi
  (hali ushlab turilgan) daromad bo'lsa — faqat 4,000 gacha yechish mumkin,
  undan ortiq so'ralsa 400 xato ("daromad hali ushlab turilgan" degan matn
  bilan).
- Status: ✅ tasdiqlangan, test: `test_teacher_payout_hold.py`
  (`test_only_the_still_held_portion_of_a_mixed_balance_is_blocked`).

### 2.5 — Admin (role=admin, teacher emas) uchun ushlab turish YO'Q
- Admin/xodimga oylik to'langanda, bu cheklov umuman qo'llanilmaydi — balans
  manfiyga tushishi mumkin (oddiy xarajat, aktsiya emas).
- Status: ✅ tasdiqlangan.

### 2.6 — ESKI (5+ kun oldingi) darsga BIRINCHI MARTA davomat qo'yish
- Guruh va dars BUGUN yaratilgan bo'lsa-yu, lesson_date o'tmishda (masalan 5
  kun oldin) bo'lsa — birinchi marta davomat qo'yish HECH QANDAY cheklovsiz
  ishlaydi (48-soatlik oyna faqat MAVJUD yozuvni tahrirlashga tegishli,
  yangi yozuv yaratishga emas; faqat "kelajakdagi sanaga oldindan" taqiqlanadi).
- Status: ✅ tasdiqlangan (2026-12-03 sessiyasida qo'lda tekshirildi).

### 2.7 — Bir guruhdagi talabalarning har biri MUSTAQIL "soat"ga ega
- Guruhdagi A talabaga 10-dekabrda, B talabaga 12-dekabrda birinchi marta
  davomat qo'yilsa — A ning tahrirlash muddati 12-dekabrgacha, B ning
  muddati 14-dekabrgacha (har biri o'z yozuvining `created_at`iga qarab,
  bir-biriga ta'sir qilmaydi).
- Status: ✅ mantiqan tasdiqlangan (kodda tekshirildi — har bir yozuv
  alohida `created_at` bilan saqlanadi va `_enforce_attendance_edit_window`
  faqat shu yozuvga qarab ishlaydi).

### 2.8 — Guruhdan chiqqan (dropped) talabaga adashib davomat belgilash
- Talaba balansida 500k puli bor, lekin u guruhdan `dropped` qilingan.
- Admin/O'qituvchi (48 soat ichida) unga adashib "keldi" belgiladi.
- Talaba guruhda faol bo'lmagani uchun dars narxi yechilmasligi kerak. Balans 500k qolishi, o'qituvchiga hech narsa yozilmasligi kerak. Tizim avtomatik "no-op" qilishi shart (`dropped` uchun bloklash yo'q — faqat moliyaviy jihatdan no-op).
- Status: ✅ tasdiqlangan (2026-12-03) — balans 500k o'zgarishsiz qoldi, `pending-charges` bo'sh, teacher balansi 0 qoldi. `_sync_lesson_charge`dagi `membership_active` tekshiruvi (`group_student.status == active`) to'g'ri ishlayapti.
- **Nega bu to'g'ri**: agar shu dars uchun hali hech qachon pul yechilmagan bo'lsa (hali "ochiq charge" yo'q), demak buni "keldi" qilib YANGI pul yechish xato bo'lar edi — shuning uchun no-op. Agar aksincha, dars ALLAQACHON charge qilingan bo'lib, keyin "sababli"ga o'zgartirilsa — bu ESKI tranzaksiyani QAYTARISH (refund), shuning uchun u har doim ishlayveradi.

### 2.9 — Muzlatilgan (frozen) talaba/guruhga davomat tegishi ENDI TO'LIQ BLOKLANADI (2026-12-04 dan)
- **Eski xatti-harakat (2026-12-03 gacha)**: `frozen` talabaga/guruhga davomat belgilash "jim" no-op bo'lib o'tar edi (pul yechilmaydi, lekin xato ham chiqmaydi) — xuddi `dropped`dagidek.
- **Muammo**: bu "jim" xatti-harakat xavfli — agar frozen talaba/guruhga asossiz ravishda "keldi" deb belgilansa-yu hech kim buni payqamasa, bu dars ABADIY bepul bo'lib qolaveradi (aynan Boriboyeva Shahnoza holatidagi kabi haqiqiy pul yo'qotish riski, faqat boshqa sabab bilan).
- **Yangi qoida (2026-12-04, `app/routers/lessons.py`)**: `frozen` holatida (ham talaba darajasida `group_student.status==frozen`, ham guruh darajasida `group.status!=active`) HECH QANDAY davomat amali (yangi belgilash HAM, tahrirlash HAM, statusidan qat'i nazar) qilib bo'lmaydi — `403` xato qaytariladi ("muzlatilgan, avval muzlatishni bekor qiling" / "Guruh faol emas, avval uni faollashtiring"). Ishlatish uchun: admin vaqtincha `active` qilib ochadi → o'qituvchi tuzatadi (bu paytda reversal ham, yangi charge ham oddiy ishlaydi) → admin yana `frozen`ga qaytaradi.
- **Sinov natijasi (2026-12-04, jonli backendda tasdiqlandi)**:
  - Talaba darajasida: frozen talabaga (group_id=2, student_id=8) yangi lessonga POST orqali davomat belgilashga urinish → `403 "O'quvchi 8 muzlatilgan, avval muzlatishni bekor qiling"`.
  - Guruh darajasida: guruh `frozen` qilinganda, O'SHA GURUHDAGI FAOL talabaga ham (student_id=4, frozen emas) davomat belgilashga urinish → `403 "Guruh faol emas, avval uni faollashtiring"` (ya'ni guruh frozen bo'lsa — ichidagi barcha talabalarga bloklanadi, faqat frozen talabaga emas).
  - `dropped` uchun bu yangi blok QO'LLANMAYDI — dropped hamon 2.8dagidek "jim no-op" bo'lib qoladi (ataylab, chunki dropped = doimiy chiqarilgan, qayta faollashtirish kutilmaydi).
- Status: ✅ yangi xususiyat sifatida amalga oshirildi va tasdiqlandi (`pytest` to'liq o'tdi + jonli API sinovi).

---

## 3. Talaba tomonidagi pul harakatlari

### 3.1 — Admin talabadan qo'lda pul yechadi (withdraw)
- Joriy real balansdan yechiladi, undan ortiq yechib bo'lmaydi.
- Status: ✅ tasdiqlangan.

### 3.2 — Hali charge qilinmagan holatda to'liq depozitni yechish
- Dars hali o'tilmagan (qarz yo'q) bo'lsa, talaba depozit qilgan to'liq
  summani to'liq yechib olish mumkin (hech narsa "ushlab turilmaydi" —
  talaba tomonida bunday cheklov umuman yo'q).
- Status: ✅ tasdiqlangan.

### 3.3 — Balans 0 holatda keldi (to'liq pending), keyin YETARSIZ depozit
- "Keldi" (balans 0, 100% pending) → admin to'liq fee'dan kam summa
  depozit qiladi → shu summaning mos ulushi teacher'ga kreditlanadi, qolgan
  qism pending charge'da qarz bo'lib qoladi (to'liq yopilmaydi).
- Status: ✅ tasdiqlangan (bu aslida 1.3-bandning 2-qadami bilan bir xil
  mexanizm).

### 3.4 — Talaba tomonida 48-soatlik ushlab turish KERAK EMASLIGI
- Sabab: refund har doim balansga XAVFSIZ qo'shiladi (keyinchalik orqaga
  qaytarilmaydi); withdraw har doim JORIY real balans bilan cheklangan
  (hech qachon "pul allaqachon chiqib ketgan, qaytarib bo'lmaydi" xavfi
  yo'q — withdraw qilingan pul darhol va to'liq tizimdan chiqadi, keyin
  qaytarib olinmaydi).
- Status: ✅ qaror sifatida qabul qilingan (kodga qo'shilmagan, chunki kerak
  emas deb topildi).

---

## 4. Hisobot/audit — topilgan va tuzatilgan XATOLAR

### 4.1 — 🐛 Audit logda avtomatik klouback "qo'lda to'lov" sifatida ko'rinishi
- **Topilgan xato**: `app/routers/admin.py`dagi `list_audit_logs` — attendance
  tuzatishdan kelib chiqqan avtomatik teacher klouback (`type=payout`,
  `lesson_id` bor) superadmin audit logda xuddi admin ATAYLAB to'lagan
  manual to'lovdek ko'rinardi.
- **Tuzatish**: faqat `lesson_id IS NULL` bo'lgan `payout` yozuvlari audit
  logga chiqadi (xuddi `stats.py`dagi `total_teacher_payouts` qanday
  filtrlagani kabi).
- Regression test: `tests/test_audit_log.py` (
  `test_attendance_correction_refund_does_not_appear_as_a_manual_deposit`
  ichida staff tomonidagi qo'shimcha assert).
- Status: ✅ tuzatildi, test tasdiqladi (tuzatishsiz FAIL, tuzatish bilan
  PASS).

### 4.2 — 🐛 `/transactions` sahifasida `total_deductions` ikki marta hisoblanishi
- **Topilgan xato**: bitta lesson+student juftligi charge→reverse→recharge
  bo'lganda, IKKITA deduction `Transaction` qatori bor (o'lik original +
  jonli qayta-charge) bir xil `(lesson_id, student_id)` bilan — eski kod
  hammasini yig'ib, o'lik qatorni ham hisoblagan (garchi uning refundi
  chiqarib tashlangan bo'lsa ham), natijada umumiy summa SUNIY oshib ketgan.
- **Tuzatish**: faqat har bir juftlikning ENG SO'NGGI deduction'i, va faqat
  shu juftlik hali "ochiq" (oxirgi marta reverse qilinmagan) bo'lsa,
  hisoblanadi.
- **Muhim izoh**: real production backup'da bu bug HECH QACHON ishga
  tushmagan (tarixda birorta ham reversal/settlement bo'lmagan — eski va
  yangi kod bir xil natija: 12,063,000). Birinchi real qayta-zaryadlash
  siklida zarar ko'rsatardi, endi oldindan tuzatilgan.
- Regression test: `tests/test_transactions_pending_total.py`.
- Status: ✅ tuzatildi.

---

## 5. Tizim bo'ylab yaxlitlik tekshiruvi

### 5.1 — `/stats/reconciliation` — barcha real talaba+o'qituvchilar bo'yicha
- Yuqoridagi barcha o'zgarishlardan keyin, real backup'dagi 187 talaba + 9
  o'qituvchi bo'yicha to'liq reconciliation ishga tushirilgan — natija: 0
  nomuvofiqlik.
- Status: ✅ tasdiqlangan (2026-12 sessiyasida).

---

## 6. Tasdiqlangan — XATO EMAS deb topilgan holatlar (shubha tug'ilgan, lekin to'g'ri ekan)

- `students.py`dagi har bir guruh uchun `total_spent` hisobi — bu
  `total_deducted - total_refunded` shaklida SIMMETRIK, shu sababli 4.2-
  banddagi xatoga o'xshash muammoga DUCHOR EMAS.
- Frontendda har bir darsga ALOHIDA "shu darsdan pul yech" tugmasi YO'Q —
  faqat umumiy, erkin summali xodim-to'lov modali bor (`StaffDetailPage.tsx`).
- Markazning "ulushi" (`total_center_revenue`) hech qachon alohida saqlanadigan
  balans emas — har doim `stats.py`da so'rov vaqtida HISOBLAB chiqariladigan
  qiymat (`total_collected_from_lessons - teacher_net_kept_from_lessons`).

---

## Bu faylni qanday ishlatish

Keyingi safar "yana tekshir" deyilsa: yuqoridagi banddan (yoki bir nechtasidan)
boshlab, HAR BIR QADAMNI qolda hisoblab, keyin xuddi shu ketma-ketlikni real
(tiklangan backup) DB ustida API orqali takrorlab, ikkisini band-band
solishtirish kerak. Yangi, hali ro'yxatda yo'q stsenariy topilsa (masalan
yangi kombinatsiya), shu faylga YANGI band sifatida qo'shiladi — ayniqsa agar
u haqiqiy xato chiqarsa (4-bo'lim kabi "🐛" belgisi bilan).
