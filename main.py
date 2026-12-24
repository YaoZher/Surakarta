import argparse
import os

os.environ.setdefault("SURAKARTA_PAPER_OPENING_ORDERING", "1")

from Class.GameManager import GameManage


def main(argv=None):
    parser = argparse.ArgumentParser(description="Start Surakarta AI.", allow_abbrev=False)
    # Compatibility with older shortcuts. Both commands use the same settings.
    parser.add_argument("--master", action="store_true", help=argparse.SUPPRESS)
    parser.parse_args(argv)
    GameManage().run()


if __name__ == "__main__":
    main()
