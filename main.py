def main():
    """Launch the kiwi CLI gateway (`uv run main.py` == `uv run kiwi`)."""
    from kiwi.__main__ import main

    raise SystemExit(main())


if __name__ == "__main__":
    main()
