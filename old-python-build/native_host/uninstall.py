"""Remove the MyDM native messaging host registry keys and manifest."""

import os
import shutil

HOST = "com.mydm.host"
CONFIG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")),
                          "MyDM")
MANIFEST_PATH = os.path.join(CONFIG_DIR, HOST + ".json")


def main() -> None:
    try:
        import winreg
        for base in (r"Software\Google\Chrome\NativeMessagingHosts",
                     r"Software\Microsoft\Edge\NativeMessagingHosts",
                     r"Software\Mozilla\NativeMessagingHosts"):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, base + "\\" + HOST)
                print("Removed:", base + "\\" + HOST)
            except OSError:
                pass
    except ImportError:
        pass
    if os.path.exists(MANIFEST_PATH):
        os.remove(MANIFEST_PATH)
        print("Removed manifest:", MANIFEST_PATH)
    print("Native host uninstalled. You can also just delete this folder.")


if __name__ == "__main__":
    main()
