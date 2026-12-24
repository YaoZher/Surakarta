import pygame
from pygame import Color, Surface, Rect

from Class import Theme, I18n
from Class.Element.ControlPanel import ControlPanel
from Class.Element.TextBox import TextBox


class UserPanel:
    def __init__(self, up:int, down:int, left:int, right:int):
        '''
            初始化UserPanel界面
            up：上边界纵坐标
            down：下边界纵坐标
            left：左边界横坐标
            right：右边界横坐标
        '''

        # 连接属性
        self.up = up
        self.down = down
        self.left = left
        self.right = right

        self.width = right - left  # UserPanel界面宽度（300）
        self.height = down - up  # UserPanel界面高度（700）
        self.rect = Rect(left, up, self.width, self.height)  # 所在矩形区域

        control_width = self.width  # 控制面板宽度（300）
        control_height = self.height // 2 - 104
        state_top = up + control_height + 10
        state_middle = state_top + 36
        state_bottom = state_top + 70
        self.winrate_rect = Rect(left + 6, state_bottom + 5, self.width - 12, 109)
        self.winrate_toggle = Rect(right - 94, state_bottom + 12, 76, 26)
        self.winrate_enabled = True
        self.winrate_online = False
        self.winrate = None
        self._fonts = {}

        self.control_up = ControlPanel( up + 10, up + control_height + 10, left, right, "黑方", "人类")  # 上控制面板
        self.stateinfo = TextBox(state_top + 8, state_middle, left + 14, left + 86, '状态', Theme.FONT_BOLD, 16, Theme.TEXT_SECONDARY, Theme.SURFACE, False)
        self.state = TextBox(state_top + 8, state_middle, left + 86, right - 14, '等待开始', Theme.FONT_REGULAR, 16, Theme.PRIMARY, Theme.SURFACE, False)
        self.ai_diagnostics = TextBox(state_middle, state_bottom - 6, left + 14, right - 14, '人工智能：等待中', Theme.FONT_REGULAR, 13, Theme.TEXT_SECONDARY, Theme.SURFACE, False)
        self.control_down = ControlPanel(down - control_height - 10, down - 10, right - control_width, right, "红方", "人类")  # 下控制面板

    def draw(self, screen:Surface):
        '''
            绘制UserPanel界面
            screen：窗口
        '''

        pygame.draw.rect(screen, Theme.APP_BG, self.rect)
        self.control_up.draw(screen)
        self.control_down.draw(screen)
        status_card = Rect(self.left + 6, self.stateinfo.up - 6, self.width - 12, self.ai_diagnostics.down - self.stateinfo.up + 12)
        pygame.draw.rect(screen, Theme.SURFACE, status_card, border_radius=Theme.CORNER_RADIUS)
        pygame.draw.rect(screen, Theme.SEPARATOR, status_card, 1, border_radius=Theme.CORNER_RADIUS)
        self.stateinfo.draw(screen)
        self.state.draw(screen)
        self.ai_diagnostics.draw(screen)
        self.draw_winrate(screen)

    @staticmethod
    def percentages(values):
        """Round by largest remainders so the three displayed shares add to 100."""
        raw = [v * 100 for v in values]
        shares = [int(v) for v in raw]
        order = sorted(range(3), key=lambda i: raw[i] - shares[i], reverse=True)
        for i in order[:100 - sum(shares)]:
            shares[i] += 1
        return shares

    def draw_winrate(self, screen):
        card = self.winrate_rect
        if self.winrate_online:
            pygame.draw.rect(screen, Theme.APP_BG, card)
            return
        pygame.draw.rect(screen, Theme.SURFACE, card, border_radius=Theme.CORNER_RADIUS)
        pygame.draw.rect(screen, Theme.SEPARATOR, card, 1, border_radius=Theme.CORNER_RADIUS)

        def box(x, y, w, h):
            return I18n.mirror_rect(Rect(card.left + x, card.top + y, w, h), card)

        def label(text, rect, size, color=Theme.TEXT_PRIMARY, bold=False):
            face = Theme.FONT_BOLD if bold else Theme.FONT_REGULAR
            surface = I18n.render_text(text, face, size, color, max_width=rect.width,
                                       max_height=rect.height, cache=self._fonts)
            screen.blit(surface, surface.get_rect(center=rect.center))

        self.winrate_toggle = box(200, 7, 76, 26)
        pygame.draw.rect(screen, Theme.PRIMARY_SOFT, self.winrate_toggle, border_radius=7)
        label("隐藏 F3" if self.winrate_enabled else "显示 F3", self.winrate_toggle, 13, Theme.PRIMARY)
        source = self.winrate[0] if self.winrate_enabled and self.winrate else None
        title = {"estimate": "胜率 · 估计", "endgame": "胜率 · 残局库",
                 "terminal": "胜率 · 已终局", "forced": "胜率 · 一步胜"}.get(source, "实时胜率")
        label(title, box(10, 7, 112, 26), 16, bold=True)
        if not self.winrate_enabled or source is None or source == "unavailable":
            note = "开局后显示胜率" if self.winrate_enabled else "胜率已隐藏"
            label("估计暂不可用" if source == "unavailable" else note,
                  box(12, 43, 264, 46), 15, Theme.TEXT_SECONDARY)
            return

        values = self.winrate[1]
        colors = (Theme.BLACK_PIECE, (172, 181, 197), Theme.RED_PIECE)
        numbers = self.percentages(values)
        # Draw cumulative endpoints to avoid pixel gaps, even for very small shares.
        previous = 0
        for i, (text, ink) in enumerate(zip(("黑胜", "和棋", "红胜"), colors)):
            end = round(sum(values[:i + 1]) * 260)
            if end > previous:
                pygame.draw.rect(screen, ink, box(14 + previous, 41, end - previous, 12))
            previous = end
            x = 9 + i * 91
            label(text, box(x, 59, 88, 17), 13, Theme.TEXT_SECONDARY)
            percent = f"{numbers[i]}%"
            if 0 < values[i] < 1:
                percent = {0: "<1%", 100: ">99%"}.get(numbers[i], percent)
            label(percent, box(x, 78, 88, 23), 19, Theme.TEXT_SECONDARY if i == 1 else ink, True)


    def runTimer(self, screen: Surface, is_up: bool):
        '''
            运行计时器
            screen：窗口
            is_up：是否是上方计时器
        '''

        if is_up:
            self.control_up.timer.run(screen)
        else:
            self.control_down.timer.run(screen)

    def stopTimer(self, is_up: bool):
        '''
            暂停计时器
            is_up：是否是上方计时器
        '''

        if is_up:
            self.control_up.timer.stop()
        else:
            self.control_down.timer.stop()

    # 开始运行计时器
    def startTimer(self, screen:Surface, is_up:bool):
        '''
            开始运行计时器
            screen：窗口
            is_up：是否是上方计时器
        '''

        if is_up:
            self.control_up.timer.start(screen)
        else:
            self.control_down.timer.start(screen)

    # 重置计时器
    def resetTimer(self, screen: Surface, is_up: bool):
        '''
            重置计时器
            screen：窗口
            is_up：是否是上方计时器
        '''

        if is_up:
            self.control_up.timer.reset(screen)
        else:
            self.control_down.timer.reset(screen)

    def getTimer_miliseconds(self, is_up: bool):
        '''
            获取计时器时间
            is_up：是否是上方计时器
        '''

        if is_up:
            return self.control_up.timer.miliseconds
        else:
            return self.control_down.timer.miliseconds

    def mouseOver_Leave(self, screen: Surface, pos: tuple):
        '''
            鼠标悬浮及离开
            screen：窗口
            pos：鼠标位置
        '''

        self.control_up.mouseOver_Leave(screen, pos)
        self.control_down.mouseOver_Leave(screen, pos)

    def mouseClick(self, pos:tuple):
        '''
            鼠标点击
            pos：鼠标点击时的位置
        '''

        for is_black, panel in ((True, self.control_up), (False, self.control_down)):
            for index, button in enumerate(panel.buttons):
                if button.is_abled and button.is_inside(pos):
                    return is_black, index

    def updateName(self, screen:Surface, new_name:str, is_up:bool):
        '''
            更新姓名
            screen：窗口
            new_name：要更新的新名字
            is_up：是否是上方控制面板
        '''

        new_name = "玩家：" + new_name
        if is_up:
            self.control_up.name = new_name
            self.control_up.text_name.updateContent(screen, new_name)
        else:
            self.control_down.name = new_name
            self.control_down.text_name.updateContent(screen, new_name)

    def activate(self, screen:Surface, is_up:bool):
        '''
            激活控制面板
            screen：窗口
            is_up：是否是上方控制面板
        '''

        if is_up:
            self.control_down.deactivate(screen)
            self.control_up.activate(screen)
        else:
            self.control_up.deactivate(screen)
            self.control_down.activate(screen)

    def updateState(self, screen:Surface, new_state:str):
        '''
            更新状态
            screen：窗口
            new_state：要更新的新状态
        '''

        self.state.updateContent(screen, new_state)

    @staticmethod
    def format_ai_diagnostics(ai) -> str:
        if ai is None:
            return "人工智能：等待中"
        data = ai.diagnostics()
        if data.get("source") in ("book", "endgame") and not data.get("time_forfeit"):
            from Class import I18n
            source = "开局库" if data["source"] == "book" else "残局库"
            return f"AI · {I18n.translate(source)} · {data['elapsed_ms']:.1f} ms"
        fields = [f"AI 深度{data['depth']}/{data['target_depth']}", f"{data['elapsed_ms']:.0f}ms"]
        remaining = data.get("remaining_ms")
        if remaining is not None:
            seconds = max(0, int(remaining // 1000))
            fields.append(f"剩余 {seconds // 60:02d}:{seconds % 60:02d}")
        # Keep the critical status visible in the same space as the node count.
        if data.get("time_forfeit"):
            fields.append("超时判负")
        elif data.get("fallback"):
            fields.append("已启用兜底")
        else:
            fields.append(f"{data['nodes']:,}节点")
        return " · ".join(fields)

    def updateAIDiagnostics(self, screen: Surface, ai) -> None:
        self.ai_diagnostics.updateContent(screen, self.format_ai_diagnostics(ai))

    def gameOver(self, screen: Surface):
        '''
            游戏结束相关变化
            screen：窗口
        '''

        self.control_up.gameOver(screen)
        self.control_down.gameOver(screen)
