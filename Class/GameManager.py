import sys
import time
from dataclasses import replace
from pathlib import Path

# 导入pygame库
import pygame
from pygame import Color, freetype
from pygame.locals import QUIT, KEYDOWN, MOUSEBUTTONDOWN, MOUSEMOTION  # 导入常用关键字常量

from Class import Theme, I18n
from Class.AISearchTask import AISearchTask
from Class.Globals import Globals
from Class.Settings import AISettings
from Class.MatchRecord import GameRecorder, load_match_info
from Class.Assembly.ChessBoard import ChessBoard
from Class.Assembly.ChessManual import ChessManual
from Class.Assembly.MyMenu import MyMenu
from Class.Assembly.UserPanel import UserPanel
from Class.Element.SettingsPanel import SettingsPanel
from Class.NetworkSession import NetworkSession, REASONS
from engine.board import Color as Side
from engine.zobrist import hash_board

chess = None
RECORDS_DIR = Path(__file__).resolve().parents[1] / "棋谱"
MATCH_INFO_PATH = Path(__file__).resolve().parents[1] / "比赛信息.json"

DEEPSEEK_ERRORS = {
    "budget": "DeepSeek 预算不足",
    "auth": "请检查 DeepSeek 密钥或余额",
    "rate_limit": "请求过多，请稍后继续",
    "network": "网络异常，请稍后继续",
    "invalid_move": "走法无效，点继续重试",
    "invalid_response": "响应异常，点继续重试",
    "config": "请检查 DeepSeek 配置",
    "cancelled": "请求取消，点继续重试",
}

#游戏管理总类
class GameManage:
    #初始化
    def __init__(self, *, deepseek_player=None):
        '''
            初始化游戏
        '''
        if getattr(self, "network", None) is not None:
            self._cancel_ai_turn()
            self.network.shutdown()
        self._ai_task = None
        # A restart clears both paid seats but must not replenish the session budget.
        self._deepseek_player = deepseek_player or getattr(self, "_deepseek_player", None)
        self._deepseek_sides = set()
        pygame.init()  # 初始化pygame
        pygame.freetype.init()  # 初始化自由字体模块

        # 连接属性
        self.width = 1400  # 窗口宽度
        self.height = 700  # 窗口高度
        self.screen = pygame.display.set_mode((self.width, self.height))  # 获取对显示系统的访问，并创建一个窗口screen，大小为1400*700
        pygame.display.set_caption('سوراكارتا' if I18n.is_rtl() else 'Surakarta AI')
        self.screen_color = Theme.APP_BG
        self.screen.fill(self.screen_color)  # 填充画布颜色
        self.chess_board = ChessBoard(0, self.height, 0, self.height)  # 棋盘（位于界面左侧的边长为700的正方形区域内）
        # A restart must also keep applied settings if saving them failed.
        self.ai_settings = getattr(self, "ai_settings", None) or AISettings.load()
        self.chess_board.apply_ai_settings(self.ai_settings)
        self.chess_board.draw(self.screen)
        self.chess_manual = ChessManual(0, self.height, self.chess_board.right, self.chess_board.right + 200, Theme.SURFACE)
        self.chess_manual.draw(self.screen)
        # # self.chess_manual.gameStart(self.screen)
        # # self.chess_manual.addRecord(self.screen,"123")
        show_winrate = getattr(getattr(self, "user_panel", None), "winrate_enabled", True)
        self.user_panel = UserPanel(0, self.height, self.chess_manual.right, self.chess_manual.right + 300)
        self.user_panel.winrate_enabled = show_winrate
        self.user_panel.draw(self.screen)
        self.menu = MyMenu(self.height, self.user_panel.right, self.width)
        self.menu.local_settings = self.ai_settings
        self.settings_panel = SettingsPanel(self.ai_settings)
        self.menu.draw(self.screen)
        pygame.display.flip()
        self.recorder = None
        self.record_error = ""
        self._record_finished = False
        self._positions = []
        self._hashes = []
        self._no_capture_plies = 0
        self.network = NetworkSession(self)
        if deepseek_player is not None:
            self._select_player(True, 1)
            self._select_player(False, 4)
        else:
            self._select_player(False, 1)
        #
        # Globals.update_game_start(False)

    def updateUserPanel(self):
        side = Globals.is_black
        self.user_panel.updateState(self.screen, "黑方正在思考…" if side else "红方正在思考…")
        self.user_panel.activate(self.screen, side)
        self.user_panel.startTimer(self.screen, side)

    def updateAIDiagnostics(self):
        ai = self.chess_board.last_ai
        if ai is not None and ai.engine_color in self._deepseek_sides:
            self._show_api_cost(ai.last_result.elapsed_ms if ai.last_result else None)
        else:
            self.user_panel.updateAIDiagnostics(self.screen, ai)

    def _show_api_cost(self, elapsed_ms=None):
        player = self._deepseek_player
        model = "Pro" if player.model == "deepseek-v4-pro" else "Flash"
        label = f"DeepSeek {model}" if elapsed_ms is None else f"DeepSeek · {elapsed_ms / 1000:.1f}s"
        self.user_panel.ai_diagnostics.updateContent(
            self.screen, f"{label} · ~{player.spent_cny:.4f} / {player.budget_cny:g} CNY"
        )

    def _select_player(self, is_black, button):
        if Globals.game_start or self.network.active:
            return
        side = Side.BLACK if is_black else Side.RED
        if button == 4:
            if self._deepseek_player is None:
                from engine.deepseek import DeepSeekError, DeepSeekPlayer
                try:
                    self._deepseek_player = DeepSeekPlayer.from_env()
                except DeepSeekError as error:
                    self.user_panel.updateState(self.screen, "请检查 DeepSeek 配置")
                    hint = "DEEPSEEK_API_KEY" if error.code == "auth" else "SURAKARTA_DEEPSEEK_*"
                    self.user_panel.ai_diagnostics.updateContent(self.screen, hint)
                    return
            self._deepseek_sides.add(side)
        else:
            self._deepseek_sides.discard(side)
        if button == 0:
            self.chess_board.stopAI(is_black)
        else:
            self.chess_board.startAI(is_black)
        panel = self.user_panel.control_up if is_black else self.user_panel.control_down
        panel.select_player(button)
        panel.drawButton(self.screen)
        self.user_panel.updateName(self.screen, {0: "人类", 1: "本地 AI", 4: "DeepSeek"}[button], is_black)
        self._show_pregame_status()

    def _show_pregame_status(self):
        if self._deepseek_sides:
            self.user_panel.updateState(self.screen, "开局后发送棋局并计费")
            self._show_api_cost()
        else:
            self.user_panel.updateState(self.screen, "等待开始")
            self.user_panel.updateAIDiagnostics(self.screen, None)

    def _nnue_ready(self):
        """Check the local model before recording a game or starting either clock."""
        players = self.chess_board.ai_black, self.chess_board.ai_red
        if not self.ai_settings.nnue or not any(
                ai.is_start and ai.engine_color not in self._deepseek_sides for ai in players):
            return True
        try:
            from engine.nnue import load_model
            load_model()
        except (ImportError, OSError, ValueError, TypeError, LookupError, RuntimeError, OverflowError):
            # Leave saved preferences intact. Show the fallback before starting a
            # game, especially if the other seat is a paid remote player.
            self.ai_settings = replace(self.ai_settings, nnue=False)
            self.chess_board.apply_ai_settings(self.ai_settings)
            self.settings_panel.settings = self.menu.local_settings = self.ai_settings
            self.menu.draw(self.screen)
            self.user_panel.updateState(self.screen, "NNUE 模型不可用")
            hint = ("已改用自动调参，开局后 DeepSeek 计费" if self._deepseek_sides
                    else "已改用自动调参，请再次点击开始")
            self.user_panel.ai_diagnostics.updateContent(self.screen, hint)
            return False
        return True

    def _local_board(self):
        adapter = self.chess_board.ai_black if Globals.is_black else self.chess_board.ai_red
        return adapter.to_engine_board(self.chess_board)

    def _track_position(self):
        board = self._local_board()
        if self._positions:
            previous = self._positions[-1]
            captured = (board.count(Side.BLACK) != previous.count(Side.BLACK) or
                        board.count(Side.RED) != previous.count(Side.RED))
            self._no_capture_plies = 0 if captured else self._no_capture_plies + 1
        self._positions.append(board)
        self._hashes.append(hash_board(board))
        for ai in (self.chess_board.ai_black, self.chess_board.ai_red):
            ai.sync_game_history(board, self._hashes, self._no_capture_plies)
        self._update_winrate()
        return board

    def _update_winrate(self):
        panel = self.user_panel
        if self.network.active or not panel.winrate_enabled or not self._positions:
            return
        try:
            from Class.WinEstimate import estimate
            value = estimate(self._positions[-1], history=tuple(self._hashes[:-1]),
                             quiet=self._no_capture_plies, limit=self.chess_board.ai_black.no_capture_limit)
            panel.winrate = value.source, (value.black, value.draw, value.red)
        except (ImportError, OSError, ValueError, ArithmeticError, KeyError, TypeError):
            panel.winrate = ("unavailable", ())
        panel.draw_winrate(self.screen)

    def _toggle_winrate(self):
        panel = self.user_panel
        if self.network.active:
            return
        panel.winrate_enabled = not panel.winrate_enabled
        if panel.winrate_enabled and self._positions and not self._record_finished:
            self._update_winrate()
        else:
            panel.draw_winrate(self.screen)

    def _finish_move(self):
        self.user_panel.stopTimer(Globals.is_black)
        self.chess_manual.addRecord(self.screen, Globals.step_record)
        Globals.update_is_black(not Globals.is_black)
        if not self._finish_if_terminal(self._track_position()):
            self.updateUserPanel()
            self._save_record("move")

    def _start_recording(self):
        # The game history must survive even if writing the record fails.
        self._track_position()
        try:
            metadata = load_match_info(MATCH_INFO_PATH)
            if self._deepseek_sides:
                for ai, color in ((self.chess_board.ai_black, "black"), (self.chess_board.ai_red, "red")):
                    player = "本地 AI" if ai.is_start else "人类"
                    if ai.engine_color in self._deepseek_sides:
                        player = self._deepseek_player.model
                    metadata[color + "_player"] = player
            rows = self.chess_board.ai_black.to_engine_board(self.chess_board).to_rows()
            self.recorder = GameRecorder(RECORDS_DIR, settings=self.ai_settings.to_dict(), metadata=metadata, initial_rows=rows)
            self._record_finished = False
            self._save_record("start")
        except (OSError, ValueError) as error:
            self.record_error = str(error)
            self.user_panel.updateState(self.screen, "保存失败，请查权限/信息")

    def _save_record(self, operation):
        if getattr(self, "recorder", None) is None:
            return None
        try:
            rows = self.chess_board.ai_black.to_engine_board(self.chess_board).to_rows()
            result = any(line.startswith("#") for line in self.chess_manual.record)
            status = "finished" if result else "ended_without_result" if self._record_finished else "interrupted" if operation in {"exit", "restart"} else "in_progress"
            return self.recorder.save(records=self.chess_manual.record, board_rows=rows, status=status,
                                      operation=operation, settings=self.recorder.settings, elapsed_ms={
                                          "black": self.user_panel.control_up.timer.miliseconds,
                                          "red": self.user_panel.control_down.timer.miliseconds})
        except (OSError, ValueError) as error:
            self.record_error = str(error)
            self.user_panel.updateState(self.screen, "保存失败，请截图备份")
            return None

    def export_record(self):
        if self._save_record("export") is None:
            return None
        try:
            path = self.recorder.export()
            self.user_panel.updateState(self.screen, "已保存至“棋谱”目录")
            return path
        except (OSError, ValueError) as error:
            self.record_error = str(error)
            self.user_panel.updateState(self.screen, "导出失败，请检查权限")
            return None

    def _finish_if_terminal(self, board=None):
        if self._record_finished:
            return True
        board = board or self._local_board()
        limit = self.chess_board.ai_black.no_capture_limit
        result = board.outcome(occurrences=self._positions.count(board),
                               no_capture_plies=self._no_capture_plies, no_capture_limit=limit)
        if result is None:
            return False
        winner = {Side.BLACK: "黑方获胜", Side.RED: "红方获胜", None: "和棋"}[result.winner]
        reason = REASONS.get(result.reason, f"连续{limit}手未吃子")
        self.game_over(result=f"# {winner}（{reason}）")
        return True

    def _cancel_ai_turn(self):
        task = self._ai_task
        if task is not None and not task.cancelled.is_set():
            task.cancelled.set()
            ai = self.chess_board.ai_black if task.board.side_to_move == Side.BLACK else self.chess_board.ai_red
            ai.stop_clock(task.finished_at)

    def _play_ai_turn(self):
        """Start or poll one search. Only the UI thread may apply the result."""
        if self.network.active or not Globals.game_start or Globals.game_stop or not self.isAIStep():
            self._cancel_ai_turn()
            return False

        ai = self.chess_board.ai_black if Globals.is_black else self.chess_board.ai_red
        task = self._ai_task
        if task is None:
            board = self._local_board()
            if self._finish_if_terminal(board):
                return False
            limits = ai.begin_turn(board)
            if limits is not None:
                now = ai.clock.now if ai.clock else time.perf_counter
                remote = self._deepseek_player if ai.engine_color in self._deepseek_sides else None
                if remote is not None:
                    self.user_panel.updateState(self.screen, "DeepSeek 正在思考…")
                    self._show_api_cost()
                self._ai_task = AISearchTask(ai.searcher, board, limits, Globals.step, now, deepseek=remote)
                self._ai_task.start()
                return False
        else:
            # A paused task must exit before a new search can reuse its caches.
            if task.is_alive():
                return False
            if task.step != Globals.step or task.board != self._local_board():
                self._cancel_ai_turn()
            self._ai_task = None
            if task.cancelled.is_set():
                return False
            # The local adapter falls back to the first legal move on failure.
            # A failed paid turn must instead leave the board untouched until an explicit retry.
            if task.deepseek is not None and (isinstance(task.result, Exception)
                                               or task.result.move not in task.board.legal_moves()):
                ai.stop_clock(task.finished_at)
                self.user_panel.stopTimer(Globals.is_black)
                Globals.update_game_stop(True)
                code = (getattr(task.result, "code", "invalid_response")
                        if isinstance(task.result, Exception) else "invalid_move")
                message = DEEPSEEK_ERRORS.get(code, "响应异常，点继续重试")
                self.user_panel.updateState(self.screen, message)
                self._show_api_cost()
                return False
            start, end = ai.finish_turn(task.board, task.result, self.chess_board,
                                        finished_at=task.finished_at)
            if start is not None and end is not None:
                self.chess_board.apply_ai_move(self.screen, ai, start, end)
                self.updateAIDiagnostics()
                self._finish_move()
                return True

        self.chess_board.last_ai = ai
        self.updateAIDiagnostics()
        if ai.time_forfeit:
            winner = "红方" if Globals.is_black else "黑方"
            loser = "黑方" if Globals.is_black else "红方"
            self.game_over(result=f"# {winner}获胜（{loser}超时）")
        return False

    def _draw_scene(self):
        """Redraw the stable scene before repainting a modal overlay."""
        self.screen.fill(self.screen_color)
        self.network.redraw()
        self.settings_panel.draw(self.screen)

    def toggle_language(self):
        """Refresh labels in place without resetting a local or online match."""
        warning = ''
        try:
            I18n.set_language('zh' if I18n.is_rtl() else 'ar', persist=True)
        except OSError:
            warning = '语言设置未保存，下次启动需重选'
        pygame.display.set_caption('سوراكارتا' if I18n.is_rtl() else 'Surakarta AI')
        if not self.network.active and self.user_panel.ai_diagnostics.content.startswith("AI · "):
            self.updateAIDiagnostics()
        self.network.redraw()
        self.settings_panel.draw(self.screen)
        self.network.panel.draw(self.screen)
        if warning:
            self.user_panel.updateState(self.screen, warning)
        pygame.display.update()

    def check_event(self):
        '''
            获取事件并响应
        '''

        for event in pygame.event.get():
            language_key = event.type == KEYDOWN and getattr(event, 'key', None) == pygame.K_F2
            language_click = (event.type == MOUSEBUTTONDOWN and getattr(event, 'button', 1) == 1
                              and not self.settings_panel.visible and not self.network.panel.visible
                              and self.menu.language_button.rect.collidepoint(event.pos))
            if language_key or language_click:
                self.toggle_language()
                continue
            # 如果鼠标点击右上角关闭按钮，则关闭，退出程序
            if event.type == QUIT:
                self.settings_panel.close()
                self._cancel_ai_turn()
                if not self.network.active:
                    self._save_record("exit")
                self.network.shutdown()
                pygame.quit()
                sys.exit()

            if event.type == KEYDOWN and getattr(event, "key", None) == pygame.K_s and getattr(event, "mod", 0) & pygame.KMOD_CTRL:
                self.export_record()
                continue

            if self.network.handle_event(event):
                continue

            if not self.settings_panel.visible and (
                    (event.type == KEYDOWN and event.key == pygame.K_F3)
                    or (event.type == MOUSEBUTTONDOWN and getattr(event, "button", 1) == 1
                        and self.user_panel.winrate_toggle.collidepoint(event.pos))):
                self._toggle_winrate()
                continue

            if self.settings_panel.visible:
                old_hover = self.settings_panel.hovered
                action = self.settings_panel.handle_event(event)
                if action == "apply":
                    if Globals.game_start:
                        self._draw_scene()
                        self.user_panel.updateState(self.screen, "对局中参数已锁定")
                        continue
                    self.ai_settings = self.settings_panel.settings.normalized()
                    self.chess_board.apply_ai_settings(self.ai_settings)
                    self.menu.local_settings = self.ai_settings
                    if self.user_panel.state.content == "NNUE 模型不可用":
                        self._show_pregame_status()
                    try:
                        self.ai_settings.save()
                    except OSError:
                        self._draw_scene()
                        self.user_panel.updateState(self.screen, "设置已应用，未保存到磁盘")
                        continue
                if action or event.type == MOUSEBUTTONDOWN or old_hover != self.settings_panel.hovered:
                    self._draw_scene()
                continue
            # 如果鼠标点击
            if event.type == MOUSEBUTTONDOWN and getattr(event, "button", 1) == 1:
                # 游戏开始并且游戏未暂停并且鼠标在棋盘范围内点击
                if Globals.game_start and not Globals.game_stop and self.chess_board.rect.collidepoint(event.pos):
                    # 人类行棋
                    if not self.isAIStep():
                        global chess  # 声明此处的chess为全局变量

                        # 选择棋子
                        chess, chess_index = self.chess_board.chooseChess(event.pos)

                        # 当前有选中棋子
                        if chess:
                            # 有被选中的棋子，该棋子不被点击并更新被选中的棋子
                            if Globals.chosen_chess:
                                Globals.chosen_chess.unclicked(self.screen)

                            chess.clicked(self.screen)  # 选中棋子被点击
                            Globals.update_chosen_chess(chess)  # 更新被选中的棋子
                            Globals.update_chosen_chess_index(chess_index)  # 更新被选中的棋子坐标
                            self.chess_board.set_selected_position(chess_index)
                            self.chess_board.draw(self.screen)
                            self.chess_board.drawChess(self.screen)
                        # 当前没选中棋子并且有被选中的棋子（有选中的棋子才有移动/吃子的意义）
                        elif Globals.chosen_chess:
                            Globals.chosen_chess.unclicked(self.screen)
                            loc_index = self.chess_board.chooseLoc(event.pos) # 选择移动位置

                            # loc_index有值
                            if loc_index:
                                self.chess_board.clear_selection()

                                # 移动棋子成功
                                if self.chess_board.moveChess(self.screen, Globals.chosen_chess_index, loc_index):
                                    self._finish_move()
                                else:
                                    self.chess_board.draw(self.screen)
                                    self.chess_board.drawChess(self.screen)

                                Globals.update_chosen_chess(None)  # 更新被选中的棋子
                                Globals.update_chosen_chess_index(None)  # 更新被选中的棋子坐标

                # 鼠标在用户面板内点击
                elif self.user_panel.rect.collidepoint(event.pos):
                    clicked = self.user_panel.mouseClick(event.pos)
                    if clicked is None:
                        continue
                    is_black, button = clicked
                    if button in (0, 1, 4):
                        self._select_player(is_black, button)
                    elif button == 2:
                        self._cancel_ai_turn()
                        self.user_panel.stopTimer(is_black)
                        Globals.update_game_stop(True)
                        if self._ai_task is not None and self._ai_task.deepseek is not None:
                            self.user_panel.updateState(self.screen, "已暂停，请求可能计费")
                    elif button == 3:
                        self.user_panel.startTimer(self.screen, is_black)
                        Globals.update_game_stop(False)
                # 鼠标在菜单内点击
                elif self.menu.rect.collidepoint(event.pos):
                    menu_button_index = self.menu.mouseClick(event.pos)  # 菜单按钮索引

                    # “开始”按钮
                    if menu_button_index == 0:
                        if not self._nnue_ready():
                            continue
                        if self.user_panel.state.content == "NNUE 模型不可用":
                            self._show_pregame_status()
                        Globals.update_game_start(True)  # 置game_start为真

                        self.chess_board.drawChess(self.screen)  # 初始化棋盘棋子，绘制棋子
                        self.chess_manual.gameStart(self.screen)  # 棋谱转为开始游戏后的状态
                        self.user_panel.updateState(self.screen, "黑方正在思考…")  # 更新状态
                        self.user_panel.stopTimer(0)  # 停用红方计时器
                        self.user_panel.startTimer(self.screen, 1)  # 启用黑方计时器
                        self.user_panel.activate(self.screen, 1)  # 激活黑方控制面板
                        self.menu.gameStart(self.screen)  # 菜单转为游戏开始后的状态
                        pygame.display.update()
                        self._start_recording()
                        # self.chess_board.moveChess(self.screen,(0,4),(0,3))
                    # “重来”按钮
                    elif menu_button_index == 1:
                        self._save_record("restart")
                        Globals.reset()  # 项目全局变量重置
                        self.__init__()  # 重新初始化
                    # ”打谱“按钮
                    elif menu_button_index == 2:
                        if self.export_record() is not None:
                            self.menu.output(self.screen)

                    # ”退出“按钮
                    elif menu_button_index == 3:
                        self._cancel_ai_turn()
                        self._save_record("exit")
                        self.network.shutdown()
                        pygame.quit()
                        sys.exit()  # 程序退出
                    elif menu_button_index == 4:
                        self.settings_panel.open(self.ai_settings)
                        self._draw_scene()

            # 鼠标移动
            if event.type == MOUSEMOTION:
                self.user_panel.mouseOver_Leave(self.screen, event.pos)  # 控制面板按钮响应
                self.menu.mouseOver_Leave(self.screen, event.pos)  # 菜单按钮响应
                # self.chess_board.mouseOver_Leave(self.screen, event.pos)

    def game_over(self, *, result=None):
        """Finish a material win or an explicitly adjudicated AI forfeit."""
        self._cancel_ai_turn()
        if result is None:
            if Globals.black == 0:
                result = "# 红方获胜"
            elif Globals.red == 0:
                result = "# 黑方获胜"
        if result is not None:
            self.chess_manual.addResult(self.screen, result)
            self.user_panel.updateState(self.screen, result.removeprefix("# "))
            # Clock forfeits can finish an otherwise nonterminal position.
            for title, values in (("黑方获胜", (1, 0, 0)), ("和棋", (0, 1, 0)), ("红方获胜", (0, 0, 1))):
                if result.removeprefix("# ").startswith(title):
                    self.user_panel.winrate = ("terminal", values)
                    self.user_panel.draw_winrate(self.screen)
                    break
        # Codex-assisted: freeze both visible timers on every game end.
        self.user_panel.stopTimer(1)
        self.user_panel.stopTimer(0)
        self.menu.gameOver(self.screen)
        self.user_panel.gameOver(self.screen)
        Globals.update_game_start(False)
        self._record_finished = True
        self._save_record("finish")

    def isAIStep(self):
        '''
            判断是否是AI落子
        '''

        # Check the current side explicitly; both AI players may be enabled.
        if Globals.is_black:
            return self.chess_board.ai_black.is_start
        return self.chess_board.ai_red.is_start

    def _tick_local_game(self):
        if not Globals.game_start or self.network.active or self.settings_panel.visible or Globals.game_stop:
            self._cancel_ai_turn()
            return
        self.user_panel.runTimer(self.screen, Globals.is_black)
        self._play_ai_turn()

    #运行
    def run(self):
        '''
            运行游戏
        '''

        frame_clock = pygame.time.Clock()
        while True:
            self.network.poll()
            self.check_event()
            if self.settings_panel.poll_probe():
                self._draw_scene()
            self._tick_local_game()
            self.network.draw()
            pygame.display.update()  # 刷新显示
            frame_clock.tick(60)
