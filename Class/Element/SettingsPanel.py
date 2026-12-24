from __future__ import annotations

from dataclasses import replace

import pygame
from pygame import Rect, Surface

from Class import Theme, I18n
from Class.DepthProbe import DepthProbe, DepthResult, estimated_probe_ms
from Class.Settings import (
    AISettings, CLOCK_OPTIONS_MS, DEPTH_OPTIONS, PROFILE_OPTIONS,
    STRENGTH_PRESETS, TIME_OPTIONS_MS,
)


_PRESET_NAMES = {"light": "轻量", "balanced": "均衡", "deep": "深入"}
_PROFILES = {"baseline": "基准", "candidate_016": "候选", "solid": "稳健",
             "paper_2022": "论文试验", "tuned_2026": "自动调参", "nnue": "NNUE 四代强化版"}


class SettingsPanel:
    """Edit a separate draft. Only Apply passes it to the two local players."""

    def __init__(self, settings: AISettings):
        self.visible = False
        self.settings = settings.normalized()
        self.hovered: str | None = None
        self.probe: DepthProbe | None = None
        self.probe_result: DepthResult | None = None
        self.probe_error = False
        self.card = Rect(300, 27, 800, 646)
        self._fonts = {}
        self._layout_language = None
        self._sync_layout()

    def _sync_layout(self):
        if self._layout_language == I18n.language():
            return
        self._layout_language = I18n.language()

        def box(x, y, w, h=38):
            rect = Rect(self.card.left + x, self.card.top + y, w, h)
            return I18n.mirror_rect(rect, self.card)

        self.close_rect = box(728, 19, 40, 40)
        self.apply_rect = box(624, 578, 144, 44)
        self.cancel_rect = box(482, 578, 130, 44)
        self.preset_rects = {key: box(32 + i * 248, 86, 240, 62)
                             for i, key in enumerate(STRENGTH_PRESETS)}
        self.probe_bar = box(32, 160, 736, 62)
        self.depth_minus = box(252, 244, 38)
        self.depth_plus = box(730, 244, 38)
        self.depth_rects = {n: box(296 + i * 36, 244, 32) for i, n in enumerate(DEPTH_OPTIONS)}
        self.time_minus = box(546, 308, 42)
        self.time_plus = box(726, 308, 42)
        self.bonus_rects = {False: box(546, 372, 107), True: box(661, 372, 107)}
        self.clock_rects = {0: box(422, 436, 108), 900_000: box(596, 436, 122)}
        self.clock_minus = box(546, 436, 42)
        self.clock_plus = box(726, 436, 42)
        self.profile_rects = {key: box(206 + i * 95, 500, 87)
                              for i, key in enumerate(_PROFILES)}
        self.controls = {
            "defaults": box(316, 19, 136),
            "dynamic_off": box(472, 19, 116), "dynamic_on": box(596, 19, 116),
            "engine_off": box(242, 581, 60), "lmr_on": box(310, 581, 84),
            "master_on": box(402, 581, 64),
            "probe": box(628, 172, 126), "adopt": box(494, 172, 122),
            "close": self.close_rect, "cancel": self.cancel_rect, "apply": self.apply_rect,
            "depth_minus": self.depth_minus, "depth_plus": self.depth_plus,
            "time_minus": self.time_minus, "time_plus": self.time_plus,
            "clock_minus": self.clock_minus, "clock_plus": self.clock_plus,
            "clock_off": self.clock_rects[0], "clock_on": self.clock_rects[900_000],
            "bonus_off": self.bonus_rects[False], "bonus_on": self.bonus_rects[True],
            **self.profile_rects, **self.preset_rects,
            **{f"depth_{n}": rect for n, rect in self.depth_rects.items()},
        }

    def open(self, settings: AISettings) -> None:
        self._reset_probe()
        self._sync_layout()
        self.settings = settings.normalized()
        self.visible = True
        self.hovered = None

    def close(self) -> None:
        self._reset_probe()
        self.visible = False
        self.hovered = None

    def _reset_probe(self) -> None:
        if self.probe is not None:
            self.probe.cancel()
        self.probe = None
        self.probe_result = None
        self.probe_error = False

    def poll_probe(self) -> bool:
        """Called on the UI thread. Only a completed, current probe can change the panel."""
        if self.probe is None or self.probe.is_alive():
            return False
        self.probe_result = self.probe.result
        self.probe_error = self.probe.error or self.probe_result is None
        self.probe = None
        return True

    def _control_at(self, pos):
        for key, rect in self.controls.items():
            if key == "adopt" and not (self.probe_result and self.probe_result.depth):
                continue
            if rect.collidepoint(pos):
                return key
        return None

    def handle_event(self, event: pygame.event.Event) -> str | None:
        if not self.visible:
            return None
        self._sync_layout()
        if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
            self.close()
            return "cancel"
        if event.type == pygame.MOUSEMOTION:
            self.hovered = self._control_at(event.pos)
            return None
        if event.type != pygame.MOUSEBUTTONDOWN or event.button != 1:
            return None
        control = self._control_at(event.pos)
        if control in {"close", "cancel", "apply"}:
            self.close()
            return "apply" if control == "apply" else "cancel"
        if control is None:
            return None
        draft = self.settings
        if control == "probe":
            running = self.probe is not None
            self._reset_probe()
            if not running:
                self.probe = DepthProbe(draft)
                try:
                    self.probe.start()
                except RuntimeError:
                    self.probe = None
                    self.probe_error = True
        elif control == "adopt":
            self.settings = replace(draft, depth=self.probe_result.depth)
        elif control == "defaults":
            self.settings = AISettings()
        elif control in STRENGTH_PRESETS:
            self.settings = draft.with_preset(control)
        elif control in {"depth_minus", "depth_plus"}:
            self.settings = replace(draft, depth=self._step(draft.depth, DEPTH_OPTIONS, control))
        elif control.startswith("depth_"):
            self.settings = replace(draft, depth=int(control.split("_")[1]))
        elif control in {"time_minus", "time_plus"}:
            self.settings = replace(draft, time_ms=self._step(draft.time_ms, TIME_OPTIONS_MS, control))
        elif control in {"bonus_off", "bonus_on"}:
            self.settings = replace(draft, endgame_bonus=control == "bonus_on")
        elif control in {"engine_off", "lmr_on", "master_on"}:
            self.settings = replace(draft, master=control == "master_on", use_lmr=control == "lmr_on")
        elif control in {"dynamic_off", "dynamic_on"}:
            self.settings = replace(draft, dynamic_depth=control == "dynamic_on")
        elif control in {"clock_minus", "clock_plus"}:
            value = self._step(draft.total_time_ms, CLOCK_OPTIONS_MS, control)
            self.settings = replace(draft, total_time_ms=value)
        elif control == "clock_off":
            self.settings = replace(draft, total_time_ms=0)
        elif control == "clock_on":
            self.settings = replace(draft, total_time_ms=draft.total_time_ms or 900_000)
        elif control == "nnue":
            self.settings = replace(draft, eval_profile="tuned_2026", nnue=True)
        elif control in PROFILE_OPTIONS:
            self.settings = replace(draft, eval_profile=control, nnue=False)
        if (draft.time_ms != self.settings.time_ms or draft.eval_profile != self.settings.eval_profile
                or draft.total_time_ms != self.settings.total_time_ms
                or draft.dynamic_depth != self.settings.dynamic_depth
                or draft.master != self.settings.master
                or draft.nnue != self.settings.nnue
                or draft.use_lmr != self.settings.use_lmr):
            self._reset_probe()
        return None

    @staticmethod
    def _step(value, options, control):
        index = options.index(value) + (1 if control.endswith("plus") else -1)
        return options[max(0, min(len(options) - 1, index))]

    @staticmethod
    def _format_ms(value):
        return f"{value // 1000} s" if value >= 1000 else f"{value} ms"

    def draw(self, screen: Surface) -> None:
        if not self.visible:
            return
        self._sync_layout()
        scrim = pygame.Surface(screen.get_size(), pygame.SRCALPHA)
        scrim.fill((20, 22, 28, 122))
        screen.blit(scrim, (0, 0))
        pygame.draw.rect(screen, Theme.SURFACE, self.card, border_radius=16)
        self._label(screen, "AI 推演设置", 18, 25, bold=True, width=260)
        self._button(screen, "defaults", "恢复默认")
        self._label(screen, "设置对本地双方 AI 生效，开局后锁定", 58, 14,
                    Theme.TEXT_SECONDARY, width=420)
        self._button(screen, "dynamic_off", "常规搜索", not self.settings.dynamic_depth)
        self._button(screen, "dynamic_on", "动态搜索", self.settings.dynamic_depth)
        self._button(screen, "close", "×", size=20)
        for key, (depth, ms) in STRENGTH_PRESETS.items():
            rect = self.preset_rects[key]
            selected = key == self.settings.preset
            self._box(screen, key, selected)
            name = Rect(rect.left, rect.top + 5, rect.width, 25)
            self._center(screen, name, _PRESET_NAMES[key], 17,
                         Theme.PRIMARY if selected else Theme.TEXT_PRIMARY, bold=True)
            info = I18n.translate("{n} 层 · {time}").format(n=depth, time=self._format_ms(ms))
            self._center(screen, name.move(0, 24), info, 13, Theme.TEXT_SECONDARY)

        self._draw_probe(screen)
        hint = "每层代表一方走一步"
        if self.settings.dynamic_depth:
            hint = "动态最多加 2 层，与残局取较大值" if self.settings.depth >= 2 else "基础深度从 2 层起可动态加深"
        self._row(screen, "基础深度", hint, 244, 212)
        self._button(screen, "depth_minus", "−", size=18)
        self._button(screen, "depth_plus", "+", size=18)
        for n in DEPTH_OPTIONS:
            self._button(screen, f"depth_{n}", str(n), n == self.settings.depth, size=15)

        self._row(screen, "单步思考", "时间不足时采用上次完整搜索的结果", 308)
        self._button(screen, "time_minus", "−", size=18)
        self._button(screen, "time_plus", "+", size=18)
        self._center(screen, self.time_minus.union(self.time_plus).inflate(-100, 0),
                     self._format_ms(self.settings.time_ms), 16, Theme.TEXT_PRIMARY, bold=True)
        self._row(screen, "残局自动加深", "剩 5–6 子加 2 层，剩 4 子及以下加 4 层", 372)
        self._button(screen, "bonus_off", "关闭", not self.settings.endgame_bonus)
        self._button(screen, "bonus_on", "开启", self.settings.endgame_bonus)
        self._row(screen, "AI 总时钟", "每方独立计时，可设 1–120 分钟", 436, 375)
        clock = self.settings.total_time_ms
        self._button(screen, "clock_off", "关闭", clock == 0)
        self._button(screen, "clock_minus", "−", size=18)
        self._button(screen, "clock_on", f"{(clock or 900_000) // 60_000}:00", clock > 0)
        self._button(screen, "clock_plus", "+", size=18)
        self._row(screen, "评估方案", self.settings.profile_label, 500, 160)
        selected = "nnue" if self.settings.nnue else self.settings.eval_profile
        for profile, label in _PROFILES.items():
            self._button(screen, profile, label, profile == selected, size=14)

        pygame.draw.line(screen, Theme.SEPARATOR, (self.card.left + 32, self.card.top + 557),
                         (self.card.right - 32, self.card.top + 557))
        hint = ("开局库、残局库、剪枝和排序" if self.settings.eval_profile == "tuned_2026"
                else "残局库、剪枝和排序")
        if self.settings.use_lmr:
            hint = "部分走法少算一层，可能改变落子"
        self._row(screen, "引擎增强", hint, 579, 200)
        self._button(screen, "engine_off", "关闭", not self.settings.master and not self.settings.use_lmr)
        self._button(screen, "lmr_on", "LMR 试验", self.settings.use_lmr, size=14)
        self._button(screen, "master_on", "增强", self.settings.master)
        self._button(screen, "cancel", "取消")
        self._button(screen, "apply", "应用", primary=True)

    def _draw_probe(self, screen):
        pygame.draw.rect(screen, Theme.SURFACE_ALT, self.probe_bar, border_radius=10)
        result = self.probe_result
        title = "本机深度建议"
        button = "测试本机"
        if self.probe_error:
            title = "测试未完成"
            detail = "请重新测试或手动选择深度"
        elif result is not None:
            button = "重新测试"
            if result.depth:
                engine = "C++" if result.backend == "native" else "Python"
                title = I18n.translate("建议 {n} 层").format(n=result.depth)
                # Keep the plus signs in left-to-right order in both languages.
                title += "  ·  " + ("\u200e" + engine + "\u200e" if I18n.is_rtl() else engine)
                detail = I18n.translate("开局 {a} 层 · 中盘 {b} 层 · 实战深度随局面变化").format(
                    a=result.depths[0], b=result.depths[1])
                used = self.settings.depth == result.depth
                self._button(screen, "adopt", "已选用" if used else "采用建议", used)
            else:
                title = "未完成第一层搜索"
                detail = "尝试增加单步时间或放宽总时钟后重试"
        else:
            seconds = round(estimated_probe_ms(self.settings) / 1000, 1)
            detail = "按当前设置测试开局和中盘，合计约 {seconds} 秒"
            if self.probe is not None:
                title = "正在测试本机…"
                detail = "预计共需 {seconds} 秒，测试不占用对局时间"
                button = "停止测试"
            detail = I18n.translate(detail).format(seconds=f"{seconds:g}")
        self._label(screen, title, 169, 16, bold=True, width=430, x=48)
        self._label(screen, detail, 195, 13, Theme.TEXT_SECONDARY, width=430, x=48)
        self._button(screen, "probe", button)

    def _row(self, screen, title, helper, y, width=485):
        self._label(screen, title, y - 2, 17, bold=True, width=width)
        self._label(screen, helper, y + 23, 13, Theme.TEXT_SECONDARY, width=width)

    def _label(self, screen, content, y, size, color=Theme.TEXT_PRIMARY, *, bold=False,
               width=670, x=32):
        text = self._render(content, size, color, bold, width)
        anchor = (self.card.left + x, self.card.top + y)
        if I18n.is_rtl():
            anchor = (self.card.right - x - text.get_width(), anchor[1])
        screen.blit(text, anchor)

    def _center(self, screen, rect, content, size, color, bold=False):
        text = self._render(content, size, color, bold, rect.width - 8)
        screen.blit(text, text.get_rect(center=rect.center))

    def _render(self, content, size, color, bold, width):
        font = Theme.FONT_BOLD if bold else Theme.FONT_REGULAR
        return I18n.render_text(content, font, size, color, max_width=width, cache=self._fonts)

    def _box(self, screen, key, selected=False, primary=False):
        rect = self.controls[key]
        hovered = self.hovered == key
        if primary:
            fill = Theme.PRIMARY_HOVER if hovered else Theme.PRIMARY
            border = fill
        else:
            fill = Theme.PRIMARY_SOFT if selected or hovered else Theme.SURFACE_ALT
            border = Theme.PRIMARY if selected or hovered else Theme.SEPARATOR
        pygame.draw.rect(screen, fill, rect, border_radius=8)
        pygame.draw.rect(screen, border, rect, 2 if selected else 1, border_radius=8)

    def _button(self, screen, key, label, selected=False, *, primary=False, size=15):
        self._box(screen, key, selected, primary)
        color = Theme.SURFACE if primary else Theme.PRIMARY if selected else Theme.TEXT_PRIMARY
        self._center(screen, self.controls[key], label, size, color, bold=primary or selected)
