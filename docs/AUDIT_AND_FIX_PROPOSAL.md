# Modme loyihasi: moliyaviy/davomat auditi — holat hisoboti

Bu hujjat ilgari (loyihaning oldingi bosqichida) aniqlangan 6 ta muammo va
ularga taklif qilingan tuzatishlarning **hozirgi haqiqiy holatini** aks
ettiradi. Har bir band: ✅ tuzatilgan, ⚠️ qisman tuzatilgan, yoki ❌ hali
tuzatilmagan deb belgilangan — kodni o'qib, qo'lda tekshirib tasdiqlangan.

Qo'lda sinalgan, tasdiqlangan moliyaviy stsenariylar ro'yxati uchun qarang:
[`docs/MANUAL_QA_SCENARIOS.md`](./MANUAL_QA_SCENARIOS.md).

---

## 1. ✅ TUZATILGAN — Epizod decoupling (pending charge qayta charge/ikki marta refund xatosi)

**Avvalgi muammo**: `Transaction` jadvalida epizodni farqlaydigan ustun
yo'q edi — bitta lesson+student juftligi bir necha marta charge/reverse
bo'lsa, `_reverse_lesson_fee` qaysi epizodga tegishli ekanini bilmay,
noto'g'ri (eski) deduction'ni topib, pulni ikkinchi marta qaytarib
yuborishi mumkin edi.

**Qanday tuzatilgan**: taklif qilingandek `Transaction.episode_id` emas,
balki `LessonCollectionEvent.episode_id` + `PendingCharge.episode_id` +
`TeacherTransaction.episode_id` orqali — har bir `charge_time` voqeasi
o'zining `id`si bilan yangi "epizod" ochadi, va `current_episode(db,
lesson_id, student_id)` (`app/core/pending_charges.py`) orqali bu epizod
hali "ochiq" (reverse qilinmagan) yoki "yopiq" ekani aniqlanadi.
`_reverse_lesson_fee` endi faqat ENG SO'NGGI deduction'ni oladi va faqat
shu epizodga tegishli `TeacherTransaction`larni klouback qiladi.

**Tasdiqlangan**: `tests/test_pending_charges_append_only.py`,
MANUAL_QA_SCENARIOS.md 1.5–1.8 bandlari (ko'p marta almashish, zanjirli
supurish, o'qituvchi almashtirilgan holatda reverse — barchasi to'g'ri
ishlaydi).

---

## 2. ❌ HALI TUZATILMAGAN — O'quvchi depozitini bekor qilish (deposit reversal) endpointi yo'q

**Muammo hali ham amalda**: admin tasodifan noto'g'ri summa depozit
qilsa (masalan 1,000,000 o'rniga 100,000), bu depozit `_settle_pending_charges`
orqali darhol eski qarzlarni yopadi va o'qituvchilarga tegishli ulushlarni
kreditlaydi. Buni "orqaga qaytarish" uchun faqat oddiy
`POST /students/{id}/withdraw` bor — bu FAQAT talaba balansidan pulni
yechadi, lekin:
- Noto'g'ri depozit sababli yopilgan `PendingCharge`larni qayta OCHMAYDI,
- O'qituvchilarga noto'g'ri kreditlangan ulushlarni QAYTARIB OLMAYDI.

Natijada, admin xato tuzatganidan keyin ham o'qituvchi balansida haqiqatda
tegishli bo'lmagan pul qolib ketishi mumkin.

**Eslatma**: `teacher`ga tegishli o'xshash "payout reversal" funksiyasi
avval mavjud bo'lgan, lekin keyinroq butunlay olib tashlangan (`git log`:
"Remove the superadmin payout-reversal feature"). Talaba-tomoni uchun
o'xshash funksiya HECH QACHON qo'shilmagan.

**Qaror kerak**: bu funksiyani qo'shish kerakmi, yoki buni faqat qo'lda
(admin tomonidan vaziyatga qarab manual tuzatish orqali) hal qilish deb
qoldiramizmi — bu alohida muhokama talab qiladi, kodga tegilmagan.

---

## 3. ✅ TUZATILGAN — Guruh holati (frozen/dropped) o'zgarganda eski darslar qayta saqlanganda pul qaytib ketishi

**Avvalgi muammo**: `should_charge` talabaning HOZIRGI guruh a'zoligi
holatiga (`group_student.status`) qarab hisoblangan, shu sababli o'tgan
haftadagi "keldi" darsiga qayta kirib saqlashda, agar talaba endi
`dropped`/`frozen` bo'lsa, tizim bu eski darsni noto'g'ri reverse qilib
yuborardi.

**Qanday tuzatilgan**: commit `48661fd` ("Stop membership status from
retroactively reversing a legitimate charge") — `_sync_lesson_charge`
endi membership holatini faqat YANGI charge yaratishda tekshiradi, allaqachon
charge qilingan (ochiq epizodli) yozuvni reverse qilish uchun emas.

---

## 4. ✅ TUZATILGAN — Dars narxi (`lesson_price`) retroaktiv o'zgarganda eski darslar noto'g'ri qayta hisoblanishi

**Avvalgi muammo**: `Lesson` modelida narx "muzlatilmagan", shu sababli
guruh narxi keyinroq o'zgarsa, eski darsni tahrirlashda YANGI narx bo'yicha
hisoblanardi.

**Qanday tuzatilgan**: commit `0a77e04` ("Lock a lesson's price in on its
first charge") — `Lesson.price` ustuni qo'shilgan, birinchi charge paytida
guruhning o'shandagi narxi shu ustunga yozib qo'yiladi va keyingi barcha
hisob-kitoblar shu muzlatilgan narxdan foydalanadi.

---

## 5. ⚠️ QISMAN TUZATILGAN — Admin/superadmin huquqi va edit-window nomutanosibligi

**a) Edit-window nomutanosibligi — ✅ TUZATILGAN**: avval 7 kunlik cheklov
faqat bitta-talabali `PUT` endpointda bor edi, ko'p-talabali `POST`
(bulk) endpointda yo'q edi — bu orqali cheklovni aylanib o'tish mumkin
edi. Hozir ikkalasida ham BIR XIL tekshiruv (`_enforce_attendance_edit_window`)
qo'llaniladi, va muddat 48 soatga qisqartirilgan (`ATTENDANCE_EDIT_WINDOW`).

**b) Admin/superadmin huquqi — ❌ HALI TUZATILMAGAN**: `POST
/lessons/{id}/attendance` va `PUT /lessons/{id}/attendance/{student_id}`
endpointlari hamon faqat `require_roles(UserRole.teacher)` bilan
cheklangan (`app/routers/lessons.py:787,928`). Admin/superadmin hozircha
davomatni backend API orqali to'g'ridan-to'g'ri tuzata olmaydi (frontendda
ham bunga mos tugma yo'q). Agar kerak bo'lsa — bu alohida qaror va huquq
modeli muhokamasi talab qiladi.

---

## 6. ⚠️ QISMAN TUZATILGAN — UI shaffofligi (pending charges / commission breakdown)

**a) Talaba tomoni — ✅ QILINGAN**: `frontend/src/pages/admin/StudentDetailPage.tsx`da
har bir `PendingCharge` (qaysi guruh, qaysi dars sanasi, summasi) jadval
ko'rinishida chiqariladi.

**b) O'qituvchi tomoni — ❌ HALI YO'Q**: `GET /teachers/{id}/pending-commission`
faqat UMUMIY summa qaytaradi (`TeacherPendingCommissionOut` — breakdown
yo'q). O'qituvchi kabinetida "qaysi dars/talabadan qancha kutilmoqda"
degan detallashtirilgan ko'rinish hali qo'shilmagan.

---

## Xulosa — hozirgi ochiq masalalar

| # | Masala | Holat |
| :-- | :-- | :-- |
| 1 | Epizod decoupling / qayta-refund | ✅ Tuzatilgan |
| 2 | Talaba depozitini bekor qilish endpointi | ❌ Ochiq — qaror kutilmoqda |
| 3 | Guruh holati o'zgarganda retroaktiv reverse | ✅ Tuzatilgan |
| 4 | Dars narxi snapshot | ✅ Tuzatilgan |
| 5a | Edit-window ikki endpointda bir xillashtirish | ✅ Tuzatilgan |
| 5b | Admin/superadmin uchun davomat tuzatish huquqi | ❌ Ochiq — qaror kutilmoqda |
| 6a | Talaba tomoni pending UI | ✅ Qilingan |
| 6b | O'qituvchi tomoni commission breakdown UI | ❌ Ochiq |

Shu jadvaldagi "❌ Ochiq" bandlar — hali hech qanday kodga tegilmagan,
faqat aniqlangan va hujjatlashtirilgan masalalar. Ularni qachon va qanday
hal qilish foydalanuvchi bilan alohida muhokama qilinadi.
