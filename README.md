# Cinema Monitor

מעקב אחרי תפוסת הקרנות בקולנוע לב, סינמטק תל אביב וסינמה סיטי (מערכת pres.global).

- `scraper/monitor.py` – פותח דפי בחירת מושבים ציבוריים וסופר מושבים פנויים/תפוסים. לא מבצע רכישה ולא מחזיק מושבים.
- `.github/workflows/monitor.yml` – רץ אוטומטית כל 3 שעות (וגם ידנית: Actions ← monitor ← Run workflow).
- `data/snapshots.jsonl` – היסטוריית הצילומים.
- `docs/index.html` + `docs/data.json` – הדשבורד (GitHub Pages, תיקיית /docs).

הוט סינמה: מערכת כרטוס אחרת, מתאם נפרד בשלב הבא.
