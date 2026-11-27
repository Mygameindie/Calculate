"""Android-only text. Everything else comes from the shared desktop catalog.

Keys here override the shared catalog where the desktop wording mentions
Windows (credential vault, folders, Windows user).
"""

from __future__ import annotations

from accountmanager import i18n

TH = {
    "m_menu": "เมนู",
    "m_back": "กลับ",
    "m_more_rows": "แสดงเพิ่ม ({shown}/{total})",
    "m_no_rows": "ยังไม่มีรายการ",
    "m_actions": "การทำงาน",
    "m_save_to_device": "บันทึกไฟล์ลงเครื่อง…",
    "m_saved_to_device": "บันทึกไฟล์แล้ว: {file}",
    "m_open_file_failed": "เปิดไฟล์ไม่ได้: {detail}",
    "m_cancelled": "ยกเลิกแล้ว",
    "m_filters": "ตัวกรอง",
    "m_apply": "ใช้ตัวกรอง",
    "m_period_custom": "กำหนดเอง",
    "m_date_hint": "ปปปป-ดด-วว",
    "m_language_button": "EN",
    "m_trend_title": "รายรับ/รายจ่าย 12 เดือนล่าสุด ({currency}) แตะเพื่อดูธุรกรรม",
    "m_categories_title": "รายจ่ายตามหมวดหมู่ ({currency}) แตะเพื่อดูธุรกรรม",
    "m_export_files": "ไฟล์ที่ส่งออก",
    "m_report_files": "ไฟล์รายงาน",
    "m_backup_actions": "เลือกการทำงานกับข้อมูลสำรอง {file}",
    "m_export_backup": "บันทึกไฟล์สำรองลงเครื่อง…",
    "m_details": "รายละเอียด",
    "m_record_payment_q": "บันทึกการชำระ",
    "m_token_android_note": "ระบบอัตโนมัติผ่าน command line มีเฉพาะในเวอร์ชัน Windows "
                            "บนโทรศัพท์จัดการได้เฉพาะคำขออนุมัติและการเพิกถอนโทเค็น",
    "m_theme_note": "บน Android แอปใช้ธีมสว่างเสมอ การตั้งค่าธีมมีผลกับเวอร์ชัน Windows",
    "m_dark_unsupported": "สว่าง (Android)",
    "m_reveal_q": "แสดงรหัสลับ",
    "m_new_secret": "รหัสลับใหม่",
    "m_secret_needed": "กรอกรหัสลับก่อน",
    "m_csv_entity": "CSV ส่งออกได้ครั้งละหนึ่งประเภท: {entity}",
    "m_error_title": "เกิดข้อผิดพลาด",
    # overrides of desktop wording
    "msg_secret_saved": "บันทึกรหัสลับใน Android Keystore แล้ว",
    "secret_placeholder": "ไม่บังคับ - เข้ารหัสด้วย Android Keystore บนเครื่องนี้เท่านั้น",
    "secret_vault_note": "รหัสลับถูกเข้ารหัสด้วยกุญแจใน Android Keystore ไม่เคยอยู่ในฐานข้อมูล "
                         "ข้อมูลสำรอง ไฟล์ส่งออก หรือบันทึกการตรวจสอบ",
    "err_secret_missing": "ไม่มีรหัสลับของข้อมูลนี้ในโทรศัพท์เครื่องนี้",
    "about_text": "Account Manager {version} (Android)\nโฟลเดอร์ข้อมูล: {data}\n"
                  "ที่เก็บรหัสลับ: {vault}\nผู้ใช้: {user}",
    "backup_info": "ข้อมูลสำรองเก็บในพื้นที่ส่วนตัวของแอป ใช้ \"บันทึกไฟล์สำรองลงเครื่อง\" "
                   "เพื่อเก็บสำเนาไว้ที่อื่น\nสำรองอัตโนมัติ: {auto} ทุก {hours} ชม. "
                   "เก็บไว้ {keep} ชุด สำรองล่าสุด: {last}",
}

EN = {
    "m_menu": "Menu",
    "m_back": "Back",
    "m_more_rows": "Show more ({shown}/{total})",
    "m_no_rows": "No records yet",
    "m_actions": "Actions",
    "m_save_to_device": "Save file to device…",
    "m_saved_to_device": "File saved: {file}",
    "m_open_file_failed": "Could not open the file: {detail}",
    "m_cancelled": "Cancelled",
    "m_filters": "Filters",
    "m_apply": "Apply filters",
    "m_period_custom": "Custom",
    "m_date_hint": "YYYY-MM-DD",
    "m_language_button": "ไทย",
    "m_trend_title": "Income/expense, last 12 months ({currency}). Tap to see transactions",
    "m_categories_title": "Expenses by category ({currency}). Tap to see transactions",
    "m_export_files": "Exported files",
    "m_report_files": "Report files",
    "m_backup_actions": "Choose an action for backup {file}",
    "m_export_backup": "Save backup file to device…",
    "m_details": "Details",
    "m_record_payment_q": "Record payment",
    "m_token_android_note": "Command-line automation exists only in the Windows version. "
                            "On the phone you can decide approval requests and revoke tokens.",
    "m_theme_note": "On Android the app always uses the light theme; the theme setting "
                    "applies to the Windows version.",
    "m_dark_unsupported": "Light (Android)",
    "m_reveal_q": "Reveal secret",
    "m_new_secret": "New secret",
    "m_secret_needed": "Enter a secret first",
    "m_csv_entity": "CSV exports one record type at a time: {entity}",
    "m_error_title": "Error",
    "msg_secret_saved": "Secret saved in the Android Keystore",
    "secret_placeholder": "Optional - encrypted with the Android Keystore on this device only",
    "secret_vault_note": "Secrets are encrypted with a key in the Android Keystore. They never "
                         "enter the database, backups, exports or the audit log.",
    "err_secret_missing": "This phone has no stored secret for this item",
    "about_text": "Account Manager {version} (Android)\nData folder: {data}\n"
                  "Secret storage: {vault}\nUser: {user}",
    "backup_info": "Backups are kept in the app's private storage. Use \"Save backup file to "
                   "device\" to keep a copy elsewhere.\nAuto backup: {auto} every {hours} h, "
                   "keep {keep}, last backup: {last}",
}

MOBILE = {"th": TH, "en": EN}


def install() -> None:
    """Merge the Android text into the shared catalogs (in this process only),
    so messages raised by the shared ledger code use the Android wording too."""
    for lang, extra in MOBILE.items():
        i18n.LANGUAGES[lang].update(extra)


tr = i18n.tr
