import os
os.environ.setdefault("SURAKARTA_PAPER_OPENING_ORDERING", "1")

from Class.GameManager import GameManage

def main():
    gm = GameManage()
    gm.run()

if __name__ == "__main__":
    main()
