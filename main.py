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
    rf'[«"“]?\s*(\d{{1,2}})\s*[»"”]?\s+({RUS_MONTHS})\s+(\d{{4}})\s*г\.?',
    re.I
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
    """Extract only the written-out date, e.g. «05» ноября 2026 г."""
    match = DATE_RE.search(text.replace("\n", " "))
    if not match:
        return ""
    day = match.group(1).zfill(2)
    month = match.group(2).lower()
    year = match.group(3)
    return f"«{day}» {month} {year} г."

def ocr_page(page, tessdata_dir=None):
    """Recognize the act heading and the written-out date beneath its title."""
    rect = page.rect

    def recognize(region, psm):
        pix = page.get_pixmap(matrix=fitz.Matrix(3, 3), clip=region, alpha=False)
        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        img = ImageEnhance.Contrast(img).enhance(1.8)
        img = ImageEnhance.Sharpness(img).enhance(1.7)
        config = f"--oem 1 --psm {psm}"
        try:
            return pytesseract.image_to_string(img, lang="rus+eng", config=config)
        except Exception:
            return pytesseract.image_to_string(img, lang="rus", config=config)

    # Header/title area for act number and complete heading.
    heading_region = fitz.Rect(rect.x0, rect.y0, rect.x1, rect.y0 + rect.height * 0.62)
    heading_text = recognize(heading_region, 6)
    sparse_heading_text = recognize(heading_region, 11)

    # On this form the act date is on the right, below the object/title
    # description. The contract date is higher in the heading and excluded.
    date_region = fitz.Rect(
        rect.x0 + rect.width * 0.70,
        rect.y0 + rect.height * 0.14,
        rect.x0 + rect.width * 0.99,
        rect.y0 + rect.height * 0.25
    )
    date_text = recognize(date_region, 7)
    date_sparse_text = recognize(date_region, 11)
    date_block_text = recognize(date_region, 6)
    number = (extract_act_number(heading_text)
              or extract_act_number(sparse_heading_text))
    title = extract_title(heading_text) or extract_title(sparse_heading_text)
    act_date = (extract_act_date(date_text) or extract_act_date(date_sparse_text)
                or extract_act_date(date_block_text))
    combined = "\n".join((heading_text, sparse_heading_text, date_text, date_sparse_text, date_block_text))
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
        # Resizable window: start wide, but fit smaller displays.
        self.root.resizable(True, True)
        try:
            screen_w = self.root.winfo_screenwidth()
            screen_h = self.root.winfo_screenheight()
            start_w = min(1120, max(780, screen_w - 80))
            start_h = min(760, max(540, screen_h - 100))
            self.root.geometry(f"{start_w}x{start_h}")
        except Exception:
            self.root.geometry("1000x700")
        self.root.minsize(760, 520)
        self.root.configure(bg="#F3F5F8")
        self.pdf_path = tk.StringVar()
        self.output_dir = tk.StringVar()
        self.prefix = tk.StringVar(value="12")
        self.from_num = tk.StringVar()
        self.to_num = tk.StringVar()
        self.document_name = tk.StringVar(value="Технической_эксплуатацию")
        self.status = tk.StringVar(value="Выберите PDF-файл со сканами актов.")
        self.process_status = tk.StringVar(value="Ожидание запуска")
        self.progress = tk.DoubleVar(value=0)
        self.running = False
        self._setup_style()
        self._build()

    def _setup_style(self):
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TFrame", background="#F3F5F8")
        style.configure("Card.TFrame", background="#FFFFFF")
        style.configure("TLabel", background="#F3F5F8", foreground="#202938",
                        font=("Segoe UI", 10))
        style.configure("Card.TLabel", background="#FFFFFF", foreground="#202938",
                        font=("Segoe UI", 10))
        style.configure("Title.TLabel", background="#F3F5F8", foreground="#172033",
                        font=("Segoe UI Semibold", 19))
        style.configure("Subtitle.TLabel", background="#F3F5F8", foreground="#667085",
                        font=("Segoe UI", 10))
        style.configure("Section.TLabel", background="#FFFFFF", foreground="#172033",
                        font=("Segoe UI Semibold", 11))
        style.configure("Hint.TLabel", background="#FFFFFF", foreground="#7A8494",
                        font=("Segoe UI", 9))
        style.configure("TEntry", padding=(9, 7), fieldbackground="#FFFFFF",
                        bordercolor="#D8DEE8", lightcolor="#D8DEE8", darkcolor="#D8DEE8",
                        font=("Segoe UI", 10))
        style.map("TEntry", bordercolor=[("focus", "#5277D8")])
        style.configure("TButton", padding=(13, 8), background="#E9EDF4",
                        foreground="#253047", borderwidth=0, font=("Segoe UI Semibold", 9))
        style.map("TButton", background=[("active", "#DCE3EF"), ("disabled", "#E7EAF0")])
        style.configure("Accent.TButton", padding=(17, 10), background="#315ECA",
                        foreground="#FFFFFF", borderwidth=0,
                        font=("Segoe UI Semibold", 10))
        style.map("Accent.TButton", background=[("active", "#264FAF"), ("disabled", "#AAB9D9")],
                  foreground=[("disabled", "#FFFFFF")])
        style.configure("Horizontal.TProgressbar", troughcolor="#E5EAF2",
                        background="#315ECA", bordercolor="#E5EAF2", lightcolor="#315ECA",
                        darkcolor="#315ECA", thickness=9)

    def _build(self):
        # Scrollable main area so the process section remains reachable
        # on monitors with a small resolution.
        shell = ttk.Frame(self.root)
        shell.pack(fill="both", expand=True)
        shell.rowconfigure(0, weight=1)
        shell.columnconfigure(0, weight=1)

        self.canvas = tk.Canvas(shell, highlightthickness=0, bd=0, bg="#F3F5F8")
        scrollbar = ttk.Scrollbar(shell, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scrollbar.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")

        outer = ttk.Frame(self.canvas, padding=(28, 24, 28, 22))
        self._canvas_window = self.canvas.create_window((0, 0), window=outer, anchor="nw")

        def update_scroll_region(_event=None):
            self.canvas.configure(scrollregion=self.canvas.bbox("all"))

        def fit_content_width(event):
            self.canvas.itemconfigure(self._canvas_window, width=event.width)

        outer.bind("<Configure>", update_scroll_region)
        self.canvas.bind("<Configure>", fit_content_width)

        # Mouse-wheel scrolling on Windows.
        def on_mousewheel(event):
            self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

        self.canvas.bind_all("<MouseWheel>", on_mousewheel)
        ttk.Label(outer, text="Разделитель актов PDF", style="Title.TLabel").pack(anchor="w")
        ttk.Label(outer, text="Автоматическое распознавание, разделение и реестр в Excel",
                  style="Subtitle.TLabel").pack(anchor="w", pady=(3, 18))

        source = ttk.Frame(outer, style="Card.TFrame", padding=18)
        source.pack(fill="x", pady=(0, 12))
        ttk.Label(source, text="ИСХОДНЫЙ ДОКУМЕНТ", style="Section.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 12))
        ttk.Label(source, text="PDF-файл", style="Card.TLabel").grid(row=1, column=0, sticky="w")
        ttk.Entry(source, textvariable=self.pdf_path).grid(row=2, column=0, sticky="ew", pady=(5, 12))
        ttk.Button(source, text="Выбрать файл", command=self.pick_pdf).grid(row=2, column=1, padx=(10, 0), pady=(5, 12))
        ttk.Label(source, text="Папка для результатов", style="Card.TLabel").grid(row=3, column=0, sticky="w")
        ttk.Entry(source, textvariable=self.output_dir).grid(row=4, column=0, sticky="ew", pady=(5, 0))
        ttk.Button(source, text="Выбрать папку", command=self.pick_output).grid(row=4, column=1, padx=(10, 0), pady=(5, 0))
        source.columnconfigure(0, weight=1)

        naming = ttk.Frame(outer, style="Card.TFrame", padding=18)
        naming.pack(fill="x", pady=(0, 12))
        ttk.Label(naming, text="НАЗВАНИЕ ФАЙЛОВ", style="Section.TLabel").grid(
            row=0, column=0, columnspan=4, sticky="w", pady=(0, 12))
        ttk.Label(naming, text="Первоначальный номер", style="Card.TLabel").grid(row=1, column=0, sticky="w")
        ttk.Entry(naming, textvariable=self.prefix, width=14).grid(row=2, column=0, sticky="ew", padx=(0, 14), pady=(5, 0))
        ttk.Label(naming, text="Наименование", style="Card.TLabel").grid(row=1, column=1, sticky="w")
        ttk.Entry(naming, textvariable=self.document_name).grid(row=2, column=1, columnspan=3, sticky="ew", pady=(5, 0))
        ttk.Label(naming, text="Пример: 12_№100_тех.pdf  ·  13_№101_тех.pdf  ·  14_№101.1_тех.pdf",
                  style="Hint.TLabel").grid(row=3, column=0, columnspan=4, sticky="w", pady=(9, 0))
        naming.columnconfigure(1, weight=1)

        rangebox = ttk.Frame(outer, style="Card.TFrame", padding=18)
        rangebox.pack(fill="x", pady=(0, 12))
        ttk.Label(rangebox, text="ДИАПАЗОН АКТОВ", style="Section.TLabel").grid(
            row=0, column=0, columnspan=4, sticky="w", pady=(0, 12))
        ttk.Label(rangebox, text="С номера", style="Card.TLabel").grid(row=1, column=0, sticky="w")
        ttk.Entry(rangebox, textvariable=self.from_num, width=18).grid(row=2, column=0, sticky="ew", padx=(0, 14), pady=(5, 0))
        ttk.Label(rangebox, text="По номер", style="Card.TLabel").grid(row=1, column=1, sticky="w")
        ttk.Entry(rangebox, textvariable=self.to_num, width=18).grid(row=2, column=1, sticky="ew", pady=(5, 0))
        ttk.Label(rangebox, text="Оставьте оба поля пустыми, чтобы обработать все акты.",
                  style="Hint.TLabel").grid(row=3, column=0, columnspan=4, sticky="w", pady=(9, 0))

        actions = ttk.Frame(outer)
        actions.pack(fill="x", pady=(2, 8))
        self.btn = ttk.Button(actions, text="Начать разделение", style="Accent.TButton", command=self.start)
        self.btn.pack(side="left")
        ttk.Button(actions, text="Открыть папку результата", command=self.open_output).pack(side="right")
        ttk.Label(outer, text="ХОД ВЫПОЛНЕНИЯ", style="Section.TLabel").pack(anchor="w", pady=(10, 5))
        ttk.Label(outer, textvariable=self.process_status, style="Subtitle.TLabel", wraplength=820).pack(anchor="w", pady=(0, 7))
        ttk.Progressbar(outer, variable=self.progress, maximum=100).pack(fill="x", pady=(0, 8))
        ttk.Label(outer, textvariable=self.status, style="Subtitle.TLabel", wraplength=820).pack(anchor="w")
        ttk.Label(outer, text="В папке результата появятся отдельные PDF, реестр Excel и отчёт OCR.",
                  style="Subtitle.TLabel").pack(anchor="w", pady=(8, 0))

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
        self.process_status.set("Подготовка к обработке PDF…")
        self.status.set("Программа готовится к распознаванию страниц.")
        threading.Thread(target=self.worker, daemon=True).start()

    def update_ui(self, value=None, status=None):
        def apply():
            if value is not None:
                self.progress.set(value)
            if status is not None:
                self.process_status.set(status)
        self.root.after(0, apply)

    def finish(self):
        self.root.after(0, lambda: (setattr(self, "running", False), self.btn.config(state="normal")))

    def worker(self):
        doc = None
        try:
            self.update_ui(0, "Проверка OCR и языковых модулей…")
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
            self.update_ui(0, f"Начато распознавание. Всего страниц: {total}.")
            for i, page in enumerate(doc):
                self.update_ui(45 * (i + 1) / total, f"OCR: страница {i+1} из {total} · найдено актов: {len(starts)}")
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
            self.update_ui(45, f"Распознавание завершено: найдено актов — {len(starts)}; в выбранном диапазоне — {len(chosen)}. Подготовка реестра…")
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
                self.update_ui(45 + 50 * idx / len(chosen),
                               f"Сохранение PDF {idx+1} из {len(chosen)} · акт №{number} · страниц в файле: {page_count}")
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
            self.update_ui(96, "Формирование и сохранение реестра Excel…")
            wb.save(out / "Реестр_актов.xlsx")
            self.update_ui(99, "Запись отчёта OCR и завершение…")
            (out / "Отчёт_OCR.txt").write_text(
                f"Исходный файл: {src}\nСтраниц в исходном PDF: {total}\nНайдено начал актов: {len(starts)}\n"
                f"Сохранено актов: {len(chosen)}\nПрефикс имени файла: {prefix}\nНаименование: {name}\n\n" + "\n".join(log_lines),
                encoding="utf-8")
            self.update_ui(100, f"Готово: сохранено {len(chosen)} актов. Все PDF и реестр Excel созданы.")
            self.root.after(0, lambda: self.status.set(f"Результаты сохранены в папке: {out}"))
            self.root.after(0, lambda: messagebox.showinfo("Готово", f"Сохранено актов: {len(chosen)}\nРеестр: Реестр_актов.xlsx\nПапка: {out}"))
        except Exception as e:
            err = f"{type(e).__name__}: {e}\n\n{traceback.format_exc()}"
            try:
                Path(self.output_dir.get() or ".").mkdir(parents=True, exist_ok=True)
                (Path(self.output_dir.get() or ".") / "Отчёт об ошибке.txt").write_text(err, encoding="utf-8")
            except Exception:
                pass
            self.update_ui(status=f"Ошибка: {e}")
            self.root.after(0, lambda: self.status.set("Обработка остановлена из-за ошибки. Подробности записаны в отчёт об ошибке.txt."))
            self.root.after(0, lambda msg=str(e): messagebox.showerror("Ошибка", msg))
        finally:
            if doc is not None:
                doc.close()
            self.finish()


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
