"""Interactive desktop launcher. Credentials stay inside this process."""
from getpass import getpass
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from engine.deepseek import DeepSeekPlayer, DeepSeekError


def prompt():
    print("苏拉卡尔塔棋 · DeepSeek 本地对局")
    print("开局时仅向 DeepSeek 发送规则、棋盘、合法走法及判和信息。按用量收费。")
    model = input("模型  1 Flash  /  2 Pro    [1]  ").strip() or "1"
    if model not in {"1", "2"}:
        raise DeepSeekError("config")
    thinking = input("低强度思考模式较慢且费用更高。开启？[y/N]  ").strip().lower() == "y"
    budget = input("本次程序运行的估算预算（元，回车默认 2）  ").strip() or "2"
    key = os.getenv("DEEPSEEK_API_KEY", "").strip() or getpass("API Key（输入隐藏，回车确认）  ").strip()
    return DeepSeekPlayer(key, model="deepseek-flash" if model == "1" else "deepseek-v4-pro",
                          budget_cny=budget, thinking=thinking, timeout=120 if thinking else 30)


def run():
    if not sys.stdin.isatty():
        sys.exit("请在终端中启动。")
    try:
        player = prompt()
    except DeepSeekError as error:
        sys.exit("请检查输入的密钥或预算。" if error.code == "auth" else "模型或预算无效。")
    except (KeyboardInterrupt, EOFError):
        sys.exit(0)
    os.chdir(ROOT)
    from main import GameManage
    game = GameManage(deepseek_player=player)
    game.run()


if __name__ == "__main__":
    run()
