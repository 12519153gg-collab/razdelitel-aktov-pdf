import os
import re
import sys
import threading
import traceback
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import fitz
import pytesseract
from PIL import Image, ImageEnhance, ImageFilter

APP_TITLE = "Разделитель актов PDF — OCR"
RUS_MONTHS = ("января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря")
DATE_RE = re.compile(
    rf"\b(?:\d{{1,2}}\s+(?:{RUS_MONTHS})\s+\d{{4}}\s*(?:г\.?|года)?|"
    r"\d{1,2}[.\-/]\d{1,2}[.\-/]\d{2,4})\b", re.I
)
ACT_NUMBER_RE = re.compile(
    r"А\s*К\s*Т\s*(?:N|NO|NО|О|0|№)?\s*[-:#]?\s*(\d{1,6}(?:[.,]\d{1,3})?)",
    re.I
)


def resource_path(*parts):
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return root.joinpath(*parts)


def configure_tesseract():
    """Configure bundled Tesseract and verify its language data."""
    bundled = resource_path("tesseract", "tesseract.exe")
    if not bundled.is_file():
        raise FileNotFoundError(
            "В сборке не найден tesseract.exe. Пересоберите программу через GitHub Actions."
        )

    tessdata = resource_path("tesseract", "tessdata")
    required_languages = ("rus.traineddata", "eng.traineddata")
    missing = [name for name in required_languages if not (tessdata / name).is_file()]
    if missing:
        raise FileNotFoundError(
            "В сборке отсутствуют языковые файлы: "
            + ", ".join(missing)
            + f". Ожидаемая папка: {tessdata}"
        )

    pytesseract.pytesseract.tesseract_cmd = str(bundled)
    os.environ["TESSDATA_PREFIX"] = str(tessdata)
    return str(tessdata)


def normalize_ocr(text):
    text = text.upper().replace("Ё", "Е")
    text = text.replace("№", " N ")
    text = re.sub(r"(?<![А-Я])AКT", "АКТ", text)
    text = re.sub(r"(?<![А-Я])AKT", "АКТ", text)
    text = text.replace("O", "О")
    return text


def extract_act_number(text):
    """Return act number as text, preserving suffixes such as 101.1."""
    t = normalize_ocr(text)
    match = ACT_NUMBER_RE.search(t)
    if not match:
        return None
    return match.group(1).replace(",", ".")


def clean_ocr_line(line):
    line = re.sub(r"\s+", " ", line).strip(" \t-–—|:;,._")
    return line


def extract_title(text):
    """Capture the complete heading, including 'Акт №...' and its title."""
    lines = [clean_ocr_line(x) for x in text.replace("\x0c", "\n").splitlines()]
    lines = [x for x in lines if x]
    act_idx = None
    for i, line in enumerate(lines):
        if extract_act_number(line) is not None:
            act_idx = i
            break
    if act_idx is None:
        return ""

    title_parts = [lines[act_idx]]
    stop_re = re.compile(
        r"^(?:ОБЪЕКТ\b|ОБЪЕКТ:|Г\.?\s*[А-ЯЁ]|КОМИССИЯ\b|МЕСТО\s+УСТАНОВКИ|ДАТА\b)", re.I
    )
    for line in lines[act_idx + 1:]:
        if stop_re.search(line.upper()) or DATE_RE.search(line):
            break
        if extract_act_number(line) is not None:
            continue
        # Keep meaningful continuation lines that belong to a wrapped title.
        if len(line) >= 8:
            title_parts.append(line)
        if len(" ".join(title_parts)) >= 260:
            break
    return clean_ocr_line(" ".join(title_parts))


def extract_act_date(text):
    match = DATE_RE.search(text.replace("\n", " "))
    return clean_ocr_line(match.group(0)) if match else ""


def ocr_page(page, tessdata_dir=None):
    """OCR the heading area and the left-hand date area separately."""
    rect = page.rect
    upper = fitz.Rect(rect.x0, rect.y0, rect.x1, rect.y0 + rect.height * 0.62)
    left = fitz.Rect(rect.x0, rect.y0, rect.x0 + rect.width * 0.68, rect.y0 + rect.height * 0.72)

    def recognize(region, psm):
        pix = page.get_pixmap(matrix=fitz.Matrix(3, 3), clip=region, alpha=False)
        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        img = ImageEnhance.Contrast(img).enhance(1.8)
        img = ImageEnhance.Sharpness(img).enhance(1.6)
        img = img.filter(ImageFilter.MedianFilter(size=3))
        config = f"--oem 1 --psm {psm}"
        try:
            return pytesseract.image_to_string(img, lang="rus+eng", config=config)
        except Exception:
            return pytesseract.image_to_string(img, lang="rus", config=config)

    heading_text = recognize(upper, 6)
    left_text = recognize(left, 6)
    sparse_text = recognize(upper, 11)
    combined = heading_text + "\n" + left_text + "\n" + sparse_text
    number = extract_act_number(heading_text) or extract_act_number(sparse_text) or extract_act_number(left_text)
    title = extract_title(heading_text) or extract_title(sparse_text) or extract_title(left_text)
    act_date = extract_act_date(left_text) or extract_act_date(heading_text) or extract_act_date(sparse_text)
    return number, title, act_date, combined


def safe_filename_part(value):
    value = re.sub(r"[\\/:*?\"<>|]+", "", value.strip())
    value = re.sub(r"\s+", "_", value)
    value = re.sub(r"_+", "_", value).strip("._ ")
    return value or "Без_наименования"


class App:
    def __init__(self, root):
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("790x590")
        self.root.minsize(700, 540)
        self.pdf_path = tk.StringVar()
        self.output_dir = tk.StringVar()
        self.prefix = tk.StringVar(value="12")
        self.from_num = tk.StringVar()
        self.to_num = tk.StringVar()
        self.document_name = tk.StringVar(value="Технической_эксплуатацию")
        self.status = tk.StringVar(value="Выберите PDF-файл со сканами актов.")
        self.progress = tk.DoubleVar(value=0)
        self.running = False
        self._build()

    def _build(self):
        frm = ttk.Frame(self.root, padding=14)
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text="PDF-файл:").grid(row=0, column=0, sticky="w")
        ttk.Entry(frm, textvariable=self.pdf_path).grid(row=1, column=0, sticky="ew")
        ttk.Button(frm, text="Выбрать PDF", command=self.pick_pdf).grid(row=1, column=1, padx=6)
        ttk.Label(frm, text="Папка для результатов:").grid(row=2, column=0, sticky="w", pady=(8, 0))
        ttk.Entry(frm, textvariable=self.output_dir).grid(row=3, column=0, sticky="ew")
        ttk.Button(frm, text="Выбрать папку", command=self.pick_output).grid(row=3, column=1, padx=6)

        naming = ttk.LabelFrame(frm, text="Формирование названия файлов", padding=10)
        naming.grid(row=4, column=0, columnspan=2, sticky="ew", pady=10)
        ttk.Label(naming, text="Первоначальный номер файла:").grid(row=0, column=0, sticky="w")
        ttk.Entry(naming, textvariable=self.prefix, width=16).grid(row=0, column=1, padx=6, sticky="w")
        ttk.Label(naming, text="Наименование:").grid(row=1, column=0, sticky="w", pady=(8, 0))
        ttk.Entry(naming, textvariable=self.document_name, width=42).grid(row=1, column=1, columnspan=3, padx=6, sticky="ew", pady=(8, 0))
        ttk.Label(naming, text="Шаблон: номер файла (с увеличением на 1)_№номер акта_Наименование.pdf",
                  foreground="#555555").grid(row=2, column=0, columnspan=4, sticky="w", pady=(8, 0))
        ttk.Label(naming, text="Пример: 12_№100_тех.pdf, 13_№101_тех.pdf, 14_№101.1_тех.pdf",
                  foreground="#555555").grid(row=3, column=0, columnspan=4, sticky="w")

        rangebox = ttk.LabelFrame(frm, text="Диапазон номеров актов", padding=10)
        rangebox.grid(row=5, column=0, columnspan=2, sticky="ew", pady=4)
        ttk.Label(rangebox, text="С номера:").grid(row=0, column=0, sticky="w")
        ttk.Entry(rangebox, textvariable=self.from_num, width=14).grid(row=0, column=1, padx=6)
        ttk.Label(rangebox, text="По номер:").grid(row=0, column=2, padx=(18, 0))
        ttk.Entry(rangebox, textvariable=self.to_num, width=14).grid(row=0, column=3, padx=6)
        ttk.Label(rangebox, text="Укажите оба номера или оставьте оба поля пустыми.").grid(
            row=1, column=0, columnspan=4, sticky="w", pady=(8, 0))

        self.btn = ttk.Button(frm, text="Анализировать и разделить PDF", command=self.start)
        self.btn.grid(row=6, column=0, sticky="w", pady=10)
        ttk.Button(frm, text="Открыть папку результата", command=self.open_output).grid(row=6, column=1, sticky="e")
        ttk.Progressbar(frm, variable=self.progress, maximum=100).grid(row=7, column=0, columnspan=2, sticky="ew", pady=8)
        ttk.Label(frm, textvariable=self.status, wraplength=740).grid(row=8, column=0, columnspan=2, sticky="w")
        ttk.Label(frm, text="Реестр Excel: номер акта, заголовок из акта, дата акта и количество листов. "
                            "Проверьте распознанные данные перед использованием.", wraplength=740).grid(
            row=9, column=0, columnspan=2, sticky="w", pady=12)
        frm.columnconfigure(0, weight=1)
        naming.columnconfigure(1, weight=1)

    def pick_pdf(self):
        p = filedialog.askopenfilename(filetypes=[("PDF", "*.pdf")])
        if p:
            self.pdf_path.set(p)
            if not self.output_dir.get():
                self.output_dir.set(str(Path(p).parent / (Path(p).stem + "_акты")))

    def pick_output(self):
        p = filedialog.askdirectory()
        if p:
            self.output_dir.set(p)

    def open_output(self):
        p = self.output_dir.get().strip()
        if p and Path(p).exists():
            os.startfile(p)
        else:
            messagebox.showinfo("Папка результатов", "Папка ещё не создана. Сначала выполните разделение.")

    def start(self):
        if self.running:
            return
        if not self.pdf_path.get() or not Path(self.pdf_path.get()).is_file():
            messagebox.showerror("Нет PDF", "Выберите исходный PDF-файл.")
            return
        if not self.output_dir.get():
            messagebox.showerror("Нет папки", "Выберите папку для результатов.")
            return
        if not self.prefix.get().strip():
            messagebox.showerror("Нет номера", "Заполните первоначальный номер файла.")
            return
        if not self.document_name.get().strip():
            messagebox.showerror("Нет наименования", "Заполните наименование для названий файлов.")
            return
        try:
            lo = int(self.from_num.get()) if self.from_num.get().strip() else None
            hi = int(self.to_num.get()) if self.to_num.get().strip() else None
            if (lo is None) != (hi is None) or (lo is not None and lo > hi):
                raise ValueError
        except ValueError:
            messagebox.showerror("Диапазон", "Укажите оба номера актов целыми числами; начальный номер не должен превышать конечный.")
            return
        self.running = True
        self.btn.config(state="disabled")
        self.progress.set(0)
        threading.Thread(target=self.worker, daemon=True).start()

    def update_ui(self, value=None, status=None):
        def apply():
            if value is not None:
                self.progress.set(value)
            if status is not None:
                self.status.set(status)
        self.root.after(0, apply)

    def finish(self):
        self.root.after(0, lambda: (setattr(self, "running", False), self.btn.config(state="normal")))

    def worker(self):
        doc = None
        try:
            tessdata = configure_tesseract()
            pytesseract.get_tesseract_version()
            available_languages = pytesseract.get_languages()
            if "rus" not in available_languages:
                raise RuntimeError(
                    f"Русская OCR-модель не загружена. Папка языков: {tessdata}"
                )
            src = Path(self.pdf_path.get())
            out = Path(self.output_dir.get())
            out.mkdir(parents=True, exist_ok=True)
            log_lines = []
            doc = fitz.open(src)
            starts = []
            total = len(doc)
            for i, page in enumerate(doc):
                self.update_ui(45 * (i + 1) / total, f"OCR: анализ страниц {i+1}/{total}…")
                num, title, act_date, raw = ocr_page(page, tessdata)
                if num is not None:
                    starts.append({"page": i, "number": num, "title": title, "date": act_date})
                    log_lines.append(f"Страница {i+1}: акт №{num}; заголовок: {title or '[не распознан]'}; дата: {act_date or '[не распознана]'}")
            if not starts:
                raise RuntimeError("OCR не нашёл заголовки актов. Проверьте качество скана и верхнюю часть первой страницы.")

            lo = int(self.from_num.get()) if self.from_num.get().strip() else None
            hi = int(self.to_num.get()) if self.to_num.get().strip() else None
            chosen = []
            for j, item in enumerate(starts):
                end_page = starts[j + 1]["page"] - 1 if j + 1 < len(starts) else total - 1
                number_value = float(item["number"])
                if lo is None or lo <= number_value <= hi:
                    chosen.append((item, end_page))
            if not chosen:
                raise RuntimeError("Заголовки распознаны, но в заданном диапазоне актов нет.")

            import openpyxl
            from openpyxl.styles import Font, PatternFill, Alignment
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "Реестр актов"
            ws.append(["Номер", "Заголовок из акта", "Дата акта", "Количество листов"])
            for c in ws[1]:
                c.font = Font(bold=True, color="FFFFFF")
                c.fill = PatternFill("solid", fgColor="1F4E78")
                c.alignment = Alignment(wrap_text=True, vertical="center")

            try:
                first_file_number = int(self.prefix.get().strip())
            except ValueError:
                raise RuntimeError("Первоначальный номер файла должен быть целым числом, например 12.")
            prefix = safe_filename_part(self.prefix.get())
            name = safe_filename_part(self.document_name.get())
            used_names = set()
            for idx, (item, end_page) in enumerate(chosen):
                number = item["number"]
                file_number = first_file_number + idx
                start_page = item["page"]
                page_count = end_page - start_page + 1
                outname = f"{file_number}_№{number}_{name}.pdf"
                if outname.casefold() in used_names:
                    outname = f"{prefix}_№{number}_стр{start_page+1}_{name}.pdf"
                used_names.add(outname.casefold())
                self.update_ui(45 + 55 * (idx + 1) / len(chosen),
                               f"Сохранение акта №{number} ({idx+1}/{len(chosen)}), листов: {page_count}…")
                target = out / outname
                newdoc = fitz.open()
                newdoc.insert_pdf(doc, from_page=start_page, to_page=end_page)
                newdoc.save(target, garbage=4, deflate=True)
                newdoc.close()
                heading = item["title"] or f"Акт №{number}"
                if not re.search(r"\bАКТ\b", heading, re.I):
                    heading = f"Акт №{number} {heading}".strip()
                ws.append([file_number, heading, item["date"], page_count])

            for col, width in zip("ABCD", [14, 70, 24, 20]):
                ws.column_dimensions[col].width = width
            ws.freeze_panes = "A2"
            ws.auto_filter.ref = ws.dimensions
            for row in ws.iter_rows(min_row=2):
                for cell in row:
                    cell.alignment = Alignment(vertical="top", wrap_text=True)
            wb.save(out / "Реестр_актов.xlsx")
            (out / "Отчёт_OCR.txt").write_text(
                f"Исходный файл: {src}\nСтраниц в исходном PDF: {total}\nНайдено начал актов: {len(starts)}\n"
                f"Сохранено актов: {len(chosen)}\nПрефикс имени файла: {prefix}\nНаименование: {name}\n\n" + "\n".join(log_lines),
                encoding="utf-8")
            self.update_ui(100, f"Готово! Сохранено актов: {len(chosen)}. Папка: {out}")
            self.root.after(0, lambda: messagebox.showinfo("Готово", f"Сохранено актов: {len(chosen)}\nРеестр: Реестр_актов.xlsx\nПапка: {out}"))
        except Exception as e:
            err = f"{type(e).__name__}: {e}\n\n{traceback.format_exc()}"
            try:
                Path(self.output_dir.get() or ".").mkdir(parents=True, exist_ok=True)
                (Path(self.output_dir.get() or ".") / "Отчёт об ошибке.txt").write_text(err, encoding="utf-8")
            except Exception:
                pass
            self.update_ui(status=f"Ошибка: {e}")
            self.root.after(0, lambda msg=str(e): messagebox.showerror("Ошибка", msg))
        finally:
            if doc is not None:
                doc.close()
            self.finish()


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
