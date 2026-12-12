"""Generate multi-resolution Windows .ico icon for SlopTypeLess.exe."""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sloptypeless.tray import TrayState, render_tray_icon


def main() -> None:
    assets_dir = ROOT / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    ico_path = assets_dir / "sloptypeless.ico"
    base_img = render_tray_icon(TrayState.IDLE, size=256)
    base_img.save(
        ico_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print(f"Generated icon: {ico_path}")


if __name__ == "__main__":
    main()
