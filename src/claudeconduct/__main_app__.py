"""Entrypoint for the py2app .app bundle. Just calls the existing main()."""

from claudeconduct.menubar import main

if __name__ == "__main__":
    main()
