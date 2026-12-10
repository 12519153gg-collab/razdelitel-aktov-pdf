# -*- coding: utf-8 -*-
import re, os, threading, tkinter as tk
from pathlib import Path
from tkinter import ttk, filedialog, messagebox
import fitz
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment

TITLE = "Разделитель актов PDF"
# Шаблон номера на странице, после слова «Акт»
PATTERN = re.compile(r"(?is)\bакт\b[^\n]{0,180}?(?:№|N\s*о?\.?|номер)?\s*[:№#]?\s*(\d{3,5})\b")

def page_act_number(page):
    r = page.rect
    clip = fitz.Rect(r.x0, r.y0, r.x1, r.y0 + r.height * 0.48)
    txt = re.sub(r"[ \t]+", " ", page.get_text("text", clip=clip) or "")
    m = PATTERN.search(txt)
    return int(m.group(1)) if m else None

def split_pdf(pdf, folder, first=None, last=None, progress=lambda *_: None):
    src = fitz.open(str(pdf))
    starts = []
    for i, page in enumerate(src):
        n = page_act_number(page)
        if n is not None and (first is None or n >= first) and (last is None or n <= last):
            if not starts or starts[-1][1] != n:
                starts.append((i, n))
        progress(int((i+1)*50/src.page_count), f"Анализ страниц: {i+1}/{src.page_count}")
    if not starts:
        src.close()
        raise RuntimeError("Начала актов не найдены. Проверьте текстовый слой PDF и формат заголовка.")
    outdir = Path(folder); outdir.mkdir(parents=True, exist_ok=True)
    records = []
    for k, (start, number) in enumerate(starts):
        end = starts[k+1][0]-1 if k+1 < len(starts) else src.page_count-1
        doc = fitz.open(); doc.insert_pdf(src, from_page=start, to_page=end)
        name = f"Акт {number}.pdf"
        target = outdir/name
        if target.exists(): target = outdir/f"Акт {number}_стр{start+1}.pdf"
        doc.save(str(target), garbage=4, deflate=True); doc.close()
        records.append([number, target.name, start+1, end+1, end-start+1])
        progress(50+int((k+1)*45/len(starts)), f"Сохранён {target.name}")
    src.close()
    wb=Workbook(); ws=wb.active; ws.title="Реестр актов"
    ws.append(["Номер акта","Имя файла","Страница начала","Страница окончания","Количество страниц"])
    for row in records: ws.append(row)
    for c in ws[1]:
        c.font=Font(bold=True); c.fill=PatternFill("solid", fgColor="D9EAF7")
        c.alignment=Alignment(horizontal="center", wrap_text=True)
    for col,w in {"A":15,"B":32,"C":18,"D":20,"E":22}.items(): ws.column_dimensions[col].width=w
    ws.freeze_panes="A2"; ws.auto_filter.ref=ws.dimensions
    wb.save(outdir/"Реестр актов.xlsx")
    with (outdir/"Отчёт.txt").open("w",encoding="utf-8") as f:
        f.write(f"Исходный файл: {Path(pdf).name}\nСтраниц: {sum(r[4] for r in records)}\nАктов: {len(records)}\n\n")
        for r in records: f.write(f"{r[1]} — страницы {r[2]}–{r[3]} ({r[4]} стр.)\n")
        f.write("\nПроверьте границы актов и реестр перед использованием.\n")
    progress(100,"Готово")
    return records

class App(tk.Tk):
    def __init__(self):
        super().__init__(); self.title(TITLE); self.geometry("700x460"); self.minsize(620,420)
        self.pdf=tk.StringVar(); self.out=tk.StringVar(); self.first=tk.StringVar(); self.last=tk.StringVar()
        self.status=tk.StringVar(value="Выберите исходный PDF.")
        self.ui()
    def ui(self):
        root=ttk.Frame(self,padding=14); root.pack(fill="both",expand=True)
        ttk.Label(root,text="Автоматическое разделение актов PDF",font=("Segoe UI",16,"bold")).pack(anchor="w",pady=(0,8))
        ttk.Label(root,text="Поиск номера акта в верхней части страницы; все страницы до следующего акта сохраняются вместе.",wraplength=660).pack(anchor="w",pady=(0,12))
        for label,var,cmd in [("Исходный PDF",self.pdf,self.pick_pdf),("Папка результата",self.out,self.pick_out)]:
            box=ttk.LabelFrame(root,text=label,padding=9); box.pack(fill="x",pady=6)
            ttk.Entry(box,textvariable=var).pack(side="left",fill="x",expand=True)
            ttk.Button(box,text="Обзор…",command=cmd).pack(side="left",padx=(8,0))
        box=ttk.LabelFrame(root,text="Диапазон номеров (необязательно)",padding=9); box.pack(fill="x",pady=6)
        row=ttk.Frame(box); row.pack(anchor="w")
        ttk.Label(row,text="С номера:").pack(side="left"); ttk.Entry(row,textvariable=self.first,width=12).pack(side="left",padx=(6,20))
        ttk.Label(row,text="По номер:").pack(side="left"); ttk.Entry(row,textvariable=self.last,width=12).pack(side="left",padx=6)
        ttk.Label(box,text="Пустые поля — обработать все найденные акты.",foreground="#555").pack(anchor="w",pady=(5,0))
        self.bar=ttk.Progressbar(root,maximum=100); self.bar.pack(fill="x",pady=(14,5))
        ttk.Label(root,textvariable=self.status,wraplength=660).pack(anchor="w")
        buttons=ttk.Frame(root); buttons.pack(anchor="w",pady=12)
        self.go=ttk.Button(buttons,text="Разделить PDF",command=self.start); self.go.pack(side="left")
        ttk.Button(buttons,text="Открыть папку результата",command=self.open_out).pack(side="left",padx=8)
        ttk.Label(root,text="Подходит для PDF с текстовым слоем. Сканированные страницы без текста требуют OCR. После обработки проверьте Отчёт.txt и выборочно несколько актов.",foreground="#8A4B08",wraplength=660).pack(anchor="w",pady=5)
    def pick_pdf(self):
        p=filedialog.askopenfilename(filetypes=[("PDF","*.pdf")])
        if p:
            self.pdf.set(p)
            if not self.out.get(): self.out.set(str(Path(p).with_name(Path(p).stem+"_разделено")))
    def pick_out(self):
        p=filedialog.askdirectory()
        if p:self.out.set(p)
    def open_out(self):
        p=self.out.get()
        if p and Path(p).exists(): os.startfile(p)
        else: messagebox.showinfo("Папка","Сначала выберите папку результата.")
    def update_progress(self,v,msg):
        self.after(0,lambda:self.bar.configure(value=v))
        self.after(0,lambda:self.status.set(msg))
    def start(self):
        p=self.pdf.get().strip(); o=self.out.get().strip()
        if not Path(p).is_file(): return messagebox.showerror("PDF","Выберите исходный PDF.")
        if not o: return messagebox.showerror("Папка","Выберите папку результата.")
        try:
            a=int(self.first.get()) if self.first.get().strip() else None
            b=int(self.last.get()) if self.last.get().strip() else None
            if a is not None and b is not None and a>b: raise ValueError
        except ValueError: return messagebox.showerror("Диапазон","Введите корректные номера актов.")
        self.go.configure(state="disabled"); self.bar.configure(value=0)
        def work():
            try:
                result=split_pdf(p,o,a,b,self.update_progress)
                self.after(0,lambda:messagebox.showinfo("Готово",f"Создано актов: {len(result)}\nПапка: {o}\nПроверьте реестр и отчёт."))
            except Exception as e: self.after(0,lambda:messagebox.showerror("Ошибка",str(e)))
            finally:self.after(0,lambda:self.go.configure(state="normal"))
        threading.Thread(target=work,daemon=True).start()

if __name__=="__main__":
    App().mainloop()
