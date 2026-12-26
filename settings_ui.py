"""分享前体检 —— 设置窗口（勾选要清理的类别、设置干净副本后缀）。

由「打开设置.bat」调用：分享前体检.exe --settings
"""
from __future__ import annotations

import ctypes
import tkinter as tk
from pathlib import Path

import metadata_core as mc


def open_settings(module) -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    cfg = module.load_config()

    root = tk.Tk()
    root.title("分享前体检 · 设置")
    root.geometry("520x400")
    root.resizable(False, False)
    root.configure(bg="#f5f7fa")

    ink = "#1f2937"
    sub = "#6b7280"
    accent = "#2563eb"
    f_title = ("Microsoft YaHei UI", 14, "bold")
    f_body = ("Microsoft YaHei UI", 10)
    f_sub = ("Microsoft YaHei UI", 9)
    f_bold = ("Microsoft YaHei UI", 10, "bold")

    tk.Label(root, text="分享前体检 · 设置", font=f_title, fg=ink, bg="#f5f7fa").pack(anchor="w", padx=20, pady=(16, 2))
    tk.Label(root, text="勾选要清理的内容；拖进来或右键时按此设置直接处理，原图永远不动。",
             font=f_sub, fg=sub, bg="#f5f7fa").pack(anchor="w", padx=20, pady=(0, 10))

    g1 = tk.LabelFrame(root, text=" 清理内容 ", font=f_bold, bg="white", fg=ink, padx=14, pady=10)
    g1.pack(fill="x", padx=20, pady=4)
    vars_: dict[str, tk.BooleanVar] = {}
    for key, label in mc.CATEGORIES.items():
        v = tk.BooleanVar(value=bool(cfg["categories"].get(key, True)))
        vars_[key] = v
        tk.Checkbutton(g1, text=label, variable=v, font=f_body, bg="white", fg=ink,
                       activebackground="white").pack(anchor="w", pady=3)

    g2 = tk.LabelFrame(root, text=" 干净副本文件名 ", font=f_bold, bg="white", fg=ink, padx=14, pady=10)
    g2.pack(fill="x", padx=20, pady=8)
    tk.Label(g2, text="在原图同目录生成，例如 DSC02068_clean.JPG；后缀：",
             font=f_sub, fg=sub, bg="white").pack(side="left")
    suffix_var = tk.StringVar(value=cfg.get("out_suffix", "_clean"))
    tk.Entry(g2, textvariable=suffix_var, width=12, font=f_body, relief="solid", bd=1).pack(side="left", padx=6)

    msg = tk.Label(root, text="", font=f_sub, fg="#059669", bg="#f5f7fa")
    msg.pack(anchor="w", padx=20, pady=(4, 0))

    def do_save() -> None:
        new_cfg = {
            "categories": {k: bool(vars_[k].get()) for k in mc.CATEGORIES},
            "out_suffix": suffix_var.get().strip() or "_clean",
        }
        try:
            module.save_config(new_cfg)
            msg.configure(text="已保存，拖进来或右键处理时立即生效。")
        except Exception as exc:
            msg.configure(text=f"保存失败：{exc}", fg="#dc2626")

    def do_default() -> None:
        for v in vars_.values():
            v.set(True)
        suffix_var.set("_clean")
        msg.configure(text="已恢复默认勾选，点「保存设置」生效。", fg=sub)

    bar = tk.Frame(root, bg="#f5f7fa")
    bar.pack(fill="x", padx=20, pady=(8, 16))
    tk.Button(bar, text="保存设置", font=f_bold, command=do_save, bg=accent, fg="white",
              relief="flat", padx=18, pady=6, activebackground="#1d4ed8").pack(side="left", padx=(0, 8))
    tk.Button(bar, text="恢复默认", font=f_body, command=do_default, relief="groove", padx=12, pady=6).pack(side="left")
    tk.Button(bar, text="关闭", font=f_body, command=root.destroy, relief="groove", padx=12, pady=6).pack(side="right")

    root.mainloop()
