"""分享前体检 —— 照片隐私元数据批量清理（拖进来 / 右键即用，原图不动）。

用法：
    python privacy_check.py [照片或文件夹 ...]
    双击「③ 批量体检(拖进来).bat」，或选中照片右键「分享前体检」
    双击「打开设置.bat」勾选要清理的类别
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

try:
    import metadata_core as mc
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import metadata_core as mc

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
DEFAULT_DIR = ROOT / "待处理照片"
DEFAULT_CONFIG = {
    "categories": {k: True for k in mc.CATEGORIES},
    "out_suffix": "_clean",
}


def load_config() -> dict:
    try:
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
    except Exception:
        cfg = {}
    cats = cfg.get("categories") or {}
    merged = dict(DEFAULT_CONFIG)
    merged["categories"] = {k: bool(cats.get(k, True)) for k in mc.CATEGORIES}
    merged["out_suffix"] = str(cfg.get("out_suffix") or "_clean")
    return merged


def save_config(cfg: dict) -> None:
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def collect_files(args: list[str]) -> list[Path]:
    """展开命令行传入的文件或文件夹（与水印工具 collect_files 行为一致）。"""
    out: list[Path] = []
    seen: set[str] = set()
    for a in args:
        p = Path(a)
        if p.is_dir():
            items = sorted(p.rglob("*"))
        elif p.is_file():
            items = [p]
        else:
            print(f"跳过（找不到）：{a}")
            continue
        for f in items:
            if not f.is_file() or f.suffix.lower() not in mc.SUPPORTED_EXT:
                continue
            key = str(f.resolve()).lower()
            if key not in seen:
                seen.add(key)
                out.append(f)
    return out


def process_image(path: Path, cfg: dict) -> tuple[str, str]:
    """返回 (状态, 说明)，状态为 ok / skip / fail。"""
    cats = {k for k, v in (cfg.get("categories") or {}).items() if v}
    src = Path(path)
    scan = mc.scan_file(src)
    if scan.error:
        return "fail", scan.error
    if not (scan.categories & cats):
        return "skip", "无敏感项，原图未动"
    out = mc.unique_sibling_path(src, cfg.get("out_suffix", "_clean"))
    res = mc.clean_file(src, out, cats)
    if not res.ok:
        return "fail", res.message
    after = mc.scan_file(out)
    left = ", ".join(sorted(mc.CATEGORIES.get(c, c) for c in after.categories)) or "无"
    return "ok", f"{out.name}｜移除 {res.removed_bytes:,} 字节｜图像数据 0 改动｜剩余：{left}"


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = sys.argv[1:]
    if "--settings" in args:
        try:
            if getattr(sys, "frozen", False):
                import ctypes
                hwnd = ctypes.windll.kernel32.GetConsoleWindow()
                if hwnd:
                    ctypes.windll.user32.ShowWindow(hwnd, 0)
        except Exception:
            pass
        import settings_ui
        settings_ui.open_settings(sys.modules[__name__])
        return 0

    cfg = load_config()
    if not args:
        args = [str(DEFAULT_DIR)]
    files = collect_files(args)
    if not files:
        print("没有找到照片。把照片或文件夹拖到「③ 批量体检(拖进来).bat」上，或放进「待处理照片」文件夹。")
        return 0
    ok = skip = fail = 0
    for f in files:
        status, msg = process_image(f, cfg)
        if status == "ok":
            ok += 1
            print(f"OK    {f.name} -> {msg}")
        elif status == "skip":
            skip += 1
            print(f"SKIP  {f.name}（{msg}）")
        else:
            fail += 1
            print(f"FAIL  {f.name}：{msg}")
    print(f"完成 {ok}/{len(files)}（清理 {ok}，跳过 {skip}，失败 {fail}）。原图全部保持不变。")
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
