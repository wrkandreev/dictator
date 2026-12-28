import os
import queue
import sqlite3
import subprocess
import threading
import tkinter as tk
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from tkinterdnd2 import COPY, DND_FILES, REFUSE_DROP, TkinterDnD

from dictator_windows.history import History, Recording
from dictator_windows.runtime import Cancelled, Runtime, Task


BACKGROUND = "#f4f6fa"
SURFACE = "#ffffff"
TEXT = "#202d3f"
MUTED = "#53647d"
ACCENT = "#2459be"


class DictatorWindow:
    def __init__(self, root: tk.Tk, data_dir: Path):
        self.root = root
        self.history = History(data_dir)
        self.runtime = Runtime(data_dir)
        self.events = queue.Queue()
        self.task: Task | None = None
        self.ready = False
        self.closing = False
        self.error = ""
        self.records: dict[str, Recording] = {}
        self.selected: str | None = None

        root.title("Dictator — стенограммы")
        root.geometry("1000x700")
        root.minsize(800, 570)
        root.configure(background=BACKGROUND)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Control-s>", lambda _: self.save_note())
        self.build()
        self.load_history()
        self.root.after(70, self.poll)
        self.root.after_idle(self.prepare)

    def build(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TFrame", background=BACKGROUND)
        style.configure("TLabel", background=BACKGROUND, foreground=TEXT, font=("Segoe UI", 10))
        style.configure("Title.TLabel", font=("Segoe UI", 23, "bold"))
        style.configure("Heading.TLabel", font=("Segoe UI", 12, "bold"))
        style.configure("Muted.TLabel", foreground=MUTED)
        style.configure("TButton", padding=(12, 6), font=("Segoe UI", 10))
        style.configure("Primary.TButton", background=ACCENT, foreground=SURFACE)
        style.map("Primary.TButton",
                  background=[("disabled", "#dce4f2"), ("active", "#19479f")],
                  foreground=[("disabled", "#5d6b80")])
        style.configure("Treeview", background=SURFACE, foreground=TEXT, fieldbackground=SURFACE,
                        rowheight=32, font=("Segoe UI", 10))
        style.configure("Treeview.Heading", padding=(6, 6), font=("Segoe UI", 9, "bold"))
        style.map("Treeview", background=[("selected", ACCENT)], foreground=[("selected", SURFACE)])
        style.configure("Horizontal.TProgressbar", background=ACCENT, troughcolor="#e2e8f3", borderwidth=0)

        page = ttk.Frame(self.root, padding=(22, 16, 22, 16))
        page.pack(fill="both", expand=True)
        header = ttk.Frame(page)
        header.pack(fill="x", pady=(0, 12))
        ttk.Label(header, text="Dictator", style="Title.TLabel").pack(side="left")
        ttk.Button(header, text="Открыть папку стенограмм", command=self.open_folder).pack(side="right")

        drop = tk.Frame(page, background="#edf3ff", highlightbackground="#a6bfe9", highlightthickness=1,
                        padx=14, pady=14)
        drop.pack(fill="x")
        drop.columnconfigure(0, weight=1)
        drop_title = tk.Label(drop, text="Перетащите видео сюда", background="#edf3ff",
                              foreground=TEXT, font=("Segoe UI", 14, "bold"))
        drop_title.grid(row=0, column=0, sticky="w")
        self.drop_hint = tk.StringVar(value="MP4, MOV, MKV, AVI, WebM")
        drop_hint = tk.Label(drop, textvariable=self.drop_hint, background="#edf3ff",
                             foreground=MUTED, font=("Segoe UI", 10))
        drop_hint.grid(row=1, column=0, sticky="w")
        self.choose_button = ttk.Button(drop, text="Выбрать видео…", command=self.choose_file,
                                        style="Primary.TButton", state="disabled")
        self.choose_button.grid(row=0, column=1, rowspan=2, padx=(14, 0), sticky="e")
        for widget in (drop, drop_title, drop_hint, self.choose_button):
            widget.drop_target_register(DND_FILES)
            widget.dnd_bind("<<Drop>>", self.drop_file)

        status_row = ttk.Frame(page)
        status_row.pack(fill="x", pady=(8, 3))
        self.status = tk.StringVar(value="Подготовка приложения")
        ttk.Label(status_row, textvariable=self.status, style="Muted.TLabel", wraplength=500).pack(side="left")
        self.cancel_button = ttk.Button(status_row, text="Отменить", command=self.cancel, state="disabled")
        self.cancel_button.pack(side="right")
        self.retry_button = ttk.Button(status_row, text="Повторить подготовку", command=self.prepare)
        self.error_button = ttk.Button(status_row, text="Подробнее", command=self.show_error)
        self.progress = ttk.Progressbar(page, maximum=100)
        self.progress.pack(fill="x", pady=(0, 13))

        panes = ttk.Panedwindow(page, orient="horizontal")
        panes.pack(fill="both", expand=True)
        sidebar = ttk.Frame(panes, padding=(0, 0, 8, 0))
        detail = ttk.Frame(panes, padding=(10, 0, 0, 0))
        panes.add(sidebar, weight=2)
        panes.add(detail, weight=3)

        ttk.Label(sidebar, text="История", style="Heading.TLabel").pack(anchor="w", pady=(0, 7))
        self.tree = ttk.Treeview(sidebar, columns=("date", "name"), show="headings", selectmode="browse")
        self.tree.heading("date", text="Дата")
        self.tree.heading("name", text="Видео")
        self.tree.column("date", width=120, minwidth=105, stretch=False)
        self.tree.column("name", width=200, minwidth=90)
        scroll = ttk.Scrollbar(sidebar, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.select_record)

        self.record_title = tk.StringVar(value="Стенограмма")
        ttk.Label(detail, textvariable=self.record_title, style="Heading.TLabel", wraplength=460).pack(
            anchor="w", pady=(0, 7))
        self.transcript = self.text_area(detail, height=8, expand=True)
        self.transcript.configure(state="disabled")

        ttk.Label(detail, text="Личная заметка", style="Heading.TLabel").pack(anchor="w", pady=(10, 5))
        self.note = self.text_area(detail, height=3)
        self.note.configure(state="disabled")
        actions = ttk.Frame(detail)
        actions.pack(fill="x", pady=(8, 0))
        self.copy_button = ttk.Button(actions, text="Скопировать путь к TXT", command=self.copy_path,
                                      state="disabled")
        self.copy_button.pack(side="left")
        self.save_button = ttk.Button(actions, text="Сохранить заметку", command=self.save_note, state="disabled")
        self.save_button.pack(side="right")

    @staticmethod
    def text_area(parent: ttk.Frame, height: int, expand: bool = False) -> tk.Text:
        frame = ttk.Frame(parent)
        frame.pack(fill="both" if expand else "x", expand=expand)
        text = tk.Text(frame, height=height, width=20, wrap="word", undo=True, font=("Segoe UI", 10),
                       background=SURFACE, foreground=TEXT, padx=8, pady=6,
                       relief="flat", highlightthickness=1, highlightbackground="#ccd6e5")
        scroll = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        text.pack(fill="both", expand=True)
        return text

    def load_history(self, select: str | None = None) -> None:
        self.records = {record.id: record for record in self.history.list()}
        for item in self.tree.get_children():
            self.tree.delete(item)
        for record in self.records.values():
            date = datetime.fromisoformat(record.created_at).astimezone().strftime("%d.%m.%y %H:%M")
            self.tree.insert("", "end", iid=record.id, values=(date, record.source_name))
        target = select or next(iter(self.records), None)
        if target:
            self.tree.selection_set(target)
            self.tree.focus(target)
            self.tree.see(target)
            self.select_record()

    def select_record(self, _event=None) -> None:
        selection = self.tree.selection()
        if not selection or selection[0] == self.selected:
            return
        if not self.save_note(quiet=True):
            if self.selected in self.records:
                self.tree.selection_set(self.selected)
            return
        self.selected = selection[0]
        record = self.records[self.selected]
        self.record_title.set(record.source_name)
        path = self.history.transcripts / record.transcript_name
        try:
            text = path.read_text(encoding="utf-8-sig")
            self.copy_button.configure(state="normal")
        except (OSError, UnicodeError):
            text = "Не удалось открыть TXT. Проверьте, что файл есть в папке стенограмм."
            self.copy_button.configure(state="disabled")
        self.transcript.configure(state="normal")
        self.transcript.delete("1.0", "end")
        self.transcript.insert("1.0", text)
        self.transcript.configure(state="disabled")
        self.note.configure(state="normal")
        self.note.delete("1.0", "end")
        self.note.insert("1.0", record.note)
        self.note.edit_reset()
        self.save_button.configure(state="normal")

    def save_note(self, quiet: bool = False) -> bool:
        if self.selected is None:
            return True
        record = self.records[self.selected]
        note = self.note.get("1.0", "end-1c")
        if note != record.note:
            try:
                self.history.save_note(record.id, note)
            except sqlite3.Error as error:
                messagebox.showerror("Не удалось сохранить заметку", str(error), parent=self.root)
                return False
            self.records[record.id] = replace(record, note=note)
        if not quiet and self.task is None:
            self.status.set("Заметка сохранена")
        return True

    def copy_path(self) -> None:
        if self.selected is None:
            return
        path = self.history.transcripts / self.records[self.selected].transcript_name
        if not path.is_file():
            messagebox.showerror("Файл не найден", str(path), parent=self.root)
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(str(path))
        if self.task is None:
            self.status.set("Путь к TXT скопирован")

    def open_folder(self) -> None:
        try:
            self.history.transcripts.mkdir(exist_ok=True)
            if os.name == "nt":
                os.startfile(self.history.transcripts)
            else:
                subprocess.Popen(["xdg-open", str(self.history.transcripts)])
        except OSError as error:
            messagebox.showerror("Не удалось открыть папку", str(error), parent=self.root)

    def choose_file(self) -> None:
        filename = filedialog.askopenfilename(
            parent=self.root, title="Выберите видео",
            filetypes=[("Видео", "*.mp4 *.mov *.mkv *.avi *.webm *.m4v *.wmv *.mpeg *.mpg *.ts *.m2ts *.3gp *.flv"),
                       ("Все файлы", "*.*")],
        )
        if filename:
            self.start_video(Path(filename))

    def drop_file(self, event) -> str:
        if not self.ready or self.task is not None:
            return REFUSE_DROP
        files = self.root.tk.splitlist(event.data)
        if len(files) != 1:
            messagebox.showinfo("Выбор видео", "Перетащите один видеофайл.", parent=self.root)
            return REFUSE_DROP
        return COPY if self.start_video(Path(files[0])) else REFUSE_DROP

    def start_video(self, path: Path) -> bool:
        if not self.ready or self.task is not None:
            return False
        if not path.is_file():
            messagebox.showerror("Выбор видео", "Выберите видеофайл.", parent=self.root)
            return False
        self.drop_hint.set(path.name if len(path.name) <= 68 else f"{path.name[:65]}…")
        self.start("video", lambda task, progress: self.runtime.transcribe(path, self.history, task, progress))
        return True

    def prepare(self) -> None:
        if self.task is None:
            self.start("prepare", self.runtime.prepare)

    def start(self, operation, work) -> None:
        task = self.task = Task()
        self.choose_button.configure(state="disabled")
        self.cancel_button.configure(state="normal")
        self.retry_button.pack_forget()
        self.error_button.pack_forget()
        self.show_progress("Подготовка приложения" if operation == "prepare" else "Открытие видео", None)

        def progress(label: str, amount: float | None) -> None:
            self.events.put(("progress", label, amount))

        def run() -> None:
            try:
                result = work(task, progress)
            except Cancelled:
                self.events.put(("cancelled", operation))
            except Exception as error:
                if operation == "prepare":
                    try:
                        self.runtime.setup_error.write_text(str(error), encoding="utf-8")
                    except OSError:
                        pass
                self.events.put(("error", operation, str(error)))
            else:
                self.events.put(("done", operation, result))

        threading.Thread(target=run, daemon=True).start()

    def show_progress(self, label: str, amount: float | None) -> None:
        if amount is None:
            self.status.set(label)
            if str(self.progress.cget("mode")) != "indeterminate":
                self.progress.configure(mode="indeterminate")
                self.progress.start(14)
        else:
            self.progress.stop()
            self.progress.configure(mode="determinate", value=amount)
            self.status.set(f"{label} · {int(amount)}%")

    def poll(self) -> None:
        while True:
            try:
                kind, *data = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "progress":
                if self.task is not None and not self.task.cancelled.is_set():
                    self.show_progress(*data)
                continue
            if self.closing:
                self.root.destroy()
                return
            self.finish(kind, *data)
        self.root.after(70, self.poll)

    def finish(self, kind: str, operation: str, result: Recording | str | None = None) -> None:
        self.task = None
        self.progress.stop()
        self.progress.configure(mode="determinate", value=0)
        self.cancel_button.configure(state="disabled")
        if kind == "error":
            self.error = str(result)
            self.error_button.pack(side="right", padx=(0, 6))
            self.status.set("Подготовка прервана ошибкой" if operation == "prepare" else "Не удалось обработать видео")
        elif kind == "cancelled":
            self.status.set("Операция отменена")
        elif operation == "prepare":
            self.ready = True
            self.status.set("Готово к распознаванию")
        elif result is None:
            self.status.set("Речь в видео не обнаружена")
        else:
            target = result.id if self.save_note(quiet=True) else self.selected
            self.load_history(target)
            self.status.set("Стенограмма сохранена")

        if self.ready:
            self.choose_button.configure(state="normal")
        else:
            self.retry_button.pack(side="right", padx=(0, 6))

    def show_error(self) -> None:
        messagebox.showerror("Dictator", self.error[-3000:], parent=self.root)

    def cancel(self) -> None:
        if self.task is not None:
            self.cancel_button.configure(state="disabled")
            self.status.set("Отмена…")
            self.task.cancel()

    def close(self) -> None:
        if not self.save_note(quiet=True):
            return
        if self.task is None:
            self.root.destroy()
            return
        if not self.closing and messagebox.askyesno("Выход", "Прервать текущую операцию и закрыть Dictator?",
                                                    parent=self.root):
            self.closing = True
            self.cancel()


def main() -> None:
    data_dir = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "Dictator"
    if os.name != "nt":
        data_dir = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "Dictator"
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        with (data_dir / "instance.lock").open("a+b") as lock:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    messagebox.showinfo("Dictator", "Dictator уже запущен.", parent=root)
                    return
            DictatorWindow(root, data_dir)
            root.deiconify()
            root.mainloop()
    except (OSError, sqlite3.Error, tk.TclError) as error:
        messagebox.showerror("Не удалось запустить Dictator", str(error), parent=root)
