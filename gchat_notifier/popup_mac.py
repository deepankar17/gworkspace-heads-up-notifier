"""macOS banners: popup.py's stack (newest on top, "+N more", Snooze, held while you present,
click opens the message) drawn as AppKit panels instead of Tk windows.

On macOS the menu bar icon (pystray) runs AppKit on the main thread, and Tk could only run
there as well, so the banners live in that same run loop: borderless NSPanels that never take
focus (a non-activating panel that also refuses to become the key window), above other
windows and on every Space. All window work happens on the main thread; show() and the clear
calls from other threads go through PopupManager's queue, which a timer reads.

AppKit is imported on first use, so the layout helpers can be tested on any system.
"""

from __future__ import annotations

import functools
import io
import logging
import time
import types

from PIL import ImageColor

from . import macutil
from .popup import (BASE_BAR_H, BASE_H, BASE_W, NUDGE_COLOUR, SNOOZE_CHOICES, Banner, PopupManager, _palette,
                    banner_label, demo_banners)
from .watcher import clip

log = logging.getLogger(__name__)

PAD_X, PAD_Y, ICON, ICON_GAP = 12, 10, 36, 10
HEAD_H, TITLE_H, FOOT_H, CLOSE_W, TIME_W = 14, 18, 15, 16, 36
BODY_LINE_H, BODY_MAX_LINES = 15, 3
TEXT_X = PAD_X + ICON + ICON_GAP
TEXT_W = BASE_W - TEXT_X - PAD_X


# ------------------------------------------------------------------ layout (pure, tested anywhere)

def card_layout(body_h: float, width: int = BASE_W) -> dict:
    """Frames (x, y, w, h) of a banner's parts, measured from its top-left corner, and its height."""
    text_x = TEXT_X
    text_w = width - text_x - PAD_X
    body_h = min(max(body_h, BODY_LINE_H), BODY_LINE_H * BODY_MAX_LINES + 2)
    title_y = PAD_Y + HEAD_H + 2
    body_y = title_y + TITLE_H + 1
    foot_y = body_y + body_h + 4
    height = max(BASE_H, int(foot_y + FOOT_H + PAD_Y))
    close_x = width - PAD_X - CLOSE_W
    return {
        "icon": (PAD_X, PAD_Y, ICON, ICON),
        "label": (text_x, PAD_Y, close_x - TIME_W - 6 - text_x, HEAD_H),
        "time": (close_x - TIME_W - 4, PAD_Y, TIME_W, HEAD_H),
        "close": (close_x, PAD_Y - 3, CLOSE_W + PAD_X - 2, HEAD_H + 6),  # a little larger than the ✕
        "title": (text_x, title_y, text_w, TITLE_H),
        "body": (text_x, body_y, text_w, body_h),
        "foot": (text_x, foot_y, text_w, FOOT_H),
        "height": height,
    }


def hit(targets: list, x: float, y: float):
    """The action of the first target whose frame (x, y, w, h) holds the point, else None."""
    for (tx, ty, tw, th), action in targets:
        if tx <= x < tx + tw and ty <= y < ty + th:
            return action
    return None


def to_appkit_origin(x: float, y: float, height: float, primary_height: float) -> tuple[float, float]:
    """A window's top-left corner measured from the top of the primary screen, as the bottom-left
    origin AppKit uses."""
    return x, primary_height - y - height


# ------------------------------------------------------------------ AppKit classes (made on first use)

def _appkit():
    """AppKit (with Foundation's names too), imported on first use."""
    import AppKit
    return AppKit


@functools.cache
def _classes() -> types.SimpleNamespace:
    """This module's Objective-C classes, defined once per process."""
    import AppKit
    import Foundation
    import objc

    class GCNBannerPanel(AppKit.NSPanel):
        def canBecomeKeyWindow(self):  # never takes the keyboard: typing stays in your app
            return False

        def canBecomeMainWindow(self):
            return False

    class GCNBannerView(AppKit.NSView):
        """A banner's content. Every click inside lands here (hitTest_), and its card decides."""

        def isFlipped(self):  # y grows downward, as in card_layout
            return True

        def acceptsFirstMouse_(self, _event):  # our app is never active: act on the first click
            return True

        def hitTest_(self, point):
            found = objc.super(GCNBannerView, self).hitTest_(point)
            return self if found is not None else None

        def _owner(self):
            return getattr(self, "owner", None)  # None once the banner is gone

        def mouseDown_(self, event):
            if self._owner() is not None:
                point = self.convertPoint_fromView_(event.locationInWindow(), None)
                self._owner().clicked_at(point.x, point.y)

        def mouseEntered_(self, _event):
            if self._owner() is not None:
                self._owner().hover(True)

        def mouseExited_(self, _event):
            if self._owner() is not None:
                self._owner().hover(False)

    class GCNBannerCall(Foundation.NSObject):
        """Timer target: runs a Python callable once, logging (never raising) its errors."""

        def fire_(self, _timer):
            fn, self.fn = getattr(self, "fn", None), None
            if fn is not None:
                try:
                    fn()
                except Exception:
                    log.exception("banner update failed")

    return types.SimpleNamespace(Panel=GCNBannerPanel, View=GCNBannerView, Call=GCNBannerCall)


@functools.cache
def _colour(hex_colour: str):
    r, g, b = (c / 255.0 for c in ImageColor.getrgb(hex_colour))
    return _appkit().NSColor.colorWithSRGBRed_green_blue_alpha_(r, g, b, 1.0)


def _ns_image(image, points: int):
    """A PIL image as an NSImage of `points` size, drawn from twice the pixels for Retina screens."""
    ak = _appkit()
    buf = io.BytesIO()
    image.resize((points * 2, points * 2)).save(buf, "PNG")
    data = ak.NSData.dataWithBytes_length_(buf.getvalue(), len(buf.getvalue()))
    ns = ak.NSImage.alloc().initWithData_(data)
    ns.setSize_((points, points))
    return ns


@functools.cache
def _font(size: float, bold: bool = False):
    ak = _appkit()
    if bold:
        try:
            return ak.NSFont.systemFontOfSize_weight_(size, ak.NSFontWeightSemibold)
        except AttributeError:
            return ak.NSFont.boldSystemFontOfSize_(size)
    return ak.NSFont.systemFontOfSize_(size)


def _label(text: str, frame, size: float, colour: str, bold: bool = False, wrap: bool = False):
    ak = _appkit()
    field = ak.NSTextField.wrappingLabelWithString_(text) if wrap else ak.NSTextField.labelWithString_(text)
    field.setFont_(_font(size, bold))
    field.setTextColor_(_colour(colour))
    if wrap:
        field.setMaximumNumberOfLines_(BODY_MAX_LINES)
    else:
        field.setLineBreakMode_(ak.NSLineBreakByTruncatingTail)
    if frame is not None:
        field.setFrame_(ak.NSMakeRect(*frame))
    return field


def _after(ms: float, fn):
    """Run fn on the main thread after ms milliseconds; returns the NSTimer (invalidate() cancels).
    Common modes: it also runs while a menu is open."""
    ak = _appkit()
    target = _classes().Call.alloc().init()
    target.fn = fn
    timer = ak.NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(
        max(ms, 0) / 1000.0, target, b"fire:", None, False)
    ak.NSRunLoop.mainRunLoop().addTimer_forMode_(timer, ak.NSRunLoopCommonModes)
    return timer


def _stop_app() -> None:
    """End NSApplication.run(): stop, then an event so the loop notices (as pystray does)."""
    ak = _appkit()
    app = ak.NSApplication.sharedApplication()
    app.stop_(None)
    event = ak.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
        ak.NSApplicationDefined, (0, 0), 0, 0.0, 0, None, 0, 0, 0)
    app.postEvent_atStart_(event, False)


# ------------------------------------------------------------------ manager

class MacPopupManager(PopupManager):
    """PopupManager with AppKit windows. Everything below runs on the main thread."""

    def _start(self) -> None:
        try:
            ak = _appkit()
            ak.NSApplication.sharedApplication()  # windows need the app object
            self._palette = _palette(macutil.dark_mode())
            self._set_photos(self._icon_images)
        except Exception:
            log.exception("banner windows unavailable")
            self.failed = True
            self._ready.set()
            return
        self._ready.set()
        macutil.run_on_ui(lambda: self._after(100, self._drain))

    def _after(self, ms: int, fn):
        return _after(ms, fn)

    def _set_photos(self, icon_images: dict) -> None:
        """PIL icons -> NSImages (the bell for the app's own notices too). Banners on screen keep
        the image they show: their image views hold on to it."""
        self._photos = {source: _ns_image(image, ICON) for source, image in icon_images.items() if image is not None}

    def _card(self, banner: Banner) -> "_MacCard":
        return _MacCard(self, banner)

    def _more_bar(self) -> "_MacMoreBar":
        return _MacMoreBar(self)

    def guard_focus(self) -> None:
        """Nothing to guard: the panels cannot take focus at all."""


class _MacWindow:
    """A borderless, never-focused panel at the top of the stack, on every Space."""

    def __init__(self, mgr: MacPopupManager, height: int):
        ak = _appkit()
        self.mgr = mgr
        self._x = self._y = None
        self._screen_h = 0.0  # primary screen height, read when the window moves
        self._gone = False
        self.height = height
        rect = ak.NSMakeRect(-10_000, -10_000, BASE_W, height)
        panel = _classes().Panel.alloc().initWithContentRect_styleMask_backing_defer_(
            rect, ak.NSWindowStyleMaskBorderless | ak.NSWindowStyleMaskNonactivatingPanel,
            ak.NSBackingStoreBuffered, False)
        panel.setFloatingPanel_(True)
        panel.setLevel_(ak.NSStatusWindowLevel)
        panel.setCollectionBehavior_(ak.NSWindowCollectionBehaviorCanJoinAllSpaces
                                     | ak.NSWindowCollectionBehaviorStationary
                                     | ak.NSWindowCollectionBehaviorIgnoresCycle
                                     | ak.NSWindowCollectionBehaviorFullScreenAuxiliary)
        panel.setHidesOnDeactivate_(False)
        panel.setBecomesKeyOnlyIfNeeded_(True)
        panel.setReleasedWhenClosed_(False)
        panel.setOpaque_(False)
        panel.setBackgroundColor_(ak.NSColor.clearColor())
        panel.setHasShadow_(True)
        panel.setAlphaValue_(0.0)
        view = _classes().View.alloc().initWithFrame_(ak.NSMakeRect(0, 0, BASE_W, height))
        view.owner = self
        view.setWantsLayer_(True)
        layer = view.layer()
        palette = mgr._palette
        layer.setCornerRadius_(10.0)
        layer.setMasksToBounds_(True)
        layer.setBorderWidth_(1.0)
        layer.setBorderColor_(_colour(palette["border"]).CGColor())
        layer.setBackgroundColor_(_colour(palette["bg"]).CGColor())
        view.addTrackingArea_(ak.NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
            ak.NSZeroRect, ak.NSTrackingMouseEnteredAndExited | ak.NSTrackingActiveAlways
            | ak.NSTrackingInVisibleRect, view, None))
        panel.setContentView_(view)
        self.panel, self.view = panel, view

    def add(self, view) -> None:
        self.view.addSubview_(view)

    def targets(self) -> list:
        """((x, y, w, h), action) of the parts that do something else than default_click."""
        return []

    def clicked_at(self, x: float, y: float) -> None:
        action = hit(self.targets(), x, y)
        (action or self.default_click)()

    def default_click(self) -> None:
        """A click on no particular part."""

    def hover(self, inside: bool) -> None:
        """The pointer came onto (True) or left (False) the banner."""

    def move(self, x: int, y: int, slide_in: bool = False) -> None:
        if self._gone:
            return
        first = self._x is None
        self._x, self._y = x, y
        self._screen_h = macutil.primary_screen().frame().size.height
        if first:
            self.panel.orderFrontRegardless()  # visible without making our app the active one
        if first and slide_in:
            self._animate(0)
        else:
            self._place(x, y)
            self.panel.setAlphaValue_(0.97)

    def _place(self, x: float, y: float) -> None:
        self.panel.setFrameOrigin_(to_appkit_origin(x, y, self.height, self._screen_h))

    def _animate(self, step: int, steps: int = 9) -> None:
        if self._gone:
            return
        t = (step + 1) / steps
        ease = 1 - (1 - t) ** 3
        self._place(self._x + int(28 * (1 - ease)), self._y)
        self.panel.setAlphaValue_(0.97 * ease)
        if step + 1 < steps:
            _after(16, lambda: self._animate(step + 1, steps))

    def destroy(self) -> None:
        if not self._gone:
            self._gone = True
            self.view.owner = None
            self.panel.orderOut_(None)
            self.panel.close()


class _MacCard(_MacWindow):
    def __init__(self, mgr: MacPopupManager, banner: Banner):
        ak = _appkit()
        palette = mgr._palette
        body_text = clip(banner.body, 120)
        body = _label(body_text, None, 12, palette["body"], wrap=True) if body_text else None
        body_h = body.cell().cellSizeForBounds_(ak.NSMakeRect(0, 0, TEXT_W, 10_000)).height if body else 0
        parts = card_layout(body_h)
        super().__init__(mgr, parts["height"])
        self.banner = banner
        self._timer = None
        self._closing = False
        self.nudge_from = time.time()  # left alone since: on screen now
        self.hovered = False  # the pointer is on it: being read, so not left alone
        self._foot: list = []  # the footer's links, replaced by the Snooze choices
        self.close_target = (parts["close"], self.close)
        self.foot_targets: list = []  # the footer's links, then (Snooze open) the row itself

        photo = mgr._photos.get(banner.source) or mgr._photos.get("chat")
        if photo is not None:
            icon = ak.NSImageView.imageViewWithImage_(photo)
            icon.setFrame_(ak.NSMakeRect(*parts["icon"]))
            self.add(icon)
        self.add(_label(banner_label(banner), parts["label"], 10, palette["meta"]))
        self.add(_label(time.strftime("%H:%M", time.localtime(banner.at)), parts["time"], 10, palette["meta"]))
        close = _label("✕", None, 12, palette["meta"])
        close.sizeToFit()
        cx, cy, cw, ch = parts["close"]
        close.setFrameOrigin_((cx + 2, cy + 2))
        self.add(close)
        self.add(_label(clip(banner.title, 60), parts["title"], 13, palette["title"], bold=True))
        if body is not None:
            body.setFrame_(ak.NSMakeRect(*parts["body"]))
            self.add(body)
        self._foot_frame = parts["foot"]
        self._links([("Snooze", self._show_snooze_choices)]
                    + ([("Park", lambda: mgr._park(self))] if mgr.can_park(banner) else []))
        self._start_timer()

    def _links(self, links: list) -> None:
        """Lay out clickable texts in the footer, left to right."""
        for view in self._foot:
            view.removeFromSuperview()
        self._foot, self.foot_targets = [], []
        x, y, _, h = self._foot_frame
        for text, action in links:
            link = _label(text, None, 11, self.mgr._palette["link"], bold=True)
            link.sizeToFit()
            width = link.frame().size.width
            link.setFrameOrigin_((x, y))
            self.add(link)
            self._foot.append(link)
            self.foot_targets.append(((x - 2, y - 2, width + 4, h + 4), action))
            x += width + 12

    def targets(self) -> list:
        return [self.close_target, *self.foot_targets]

    def _show_snooze_choices(self) -> None:
        mgr = self.mgr
        self._links([(text, (lambda m=minutes: mgr._snooze(self, m))) for text, minutes in SNOOZE_CHOICES])
        self.foot_targets.append((self._foot_frame, lambda: None))  # a near miss between choices does nothing

    def default_click(self) -> None:
        if not self._closing:
            self.mgr._clicked(self)

    def _start_timer(self) -> None:
        if self.banner.seconds > 0:
            self._timer = _after(self.banner.seconds * 1000, self.close)

    def mark_left_alone(self) -> None:
        """An orange border, until you act on the banner."""
        if not self._gone:
            layer = self.view.layer()
            layer.setBorderWidth_(2.0)
            layer.setBorderColor_(_colour(NUDGE_COLOUR).CGColor())

    def hover(self, inside: bool) -> None:
        self.hovered = inside
        if self.banner.seconds <= 0:
            return
        if inside and self._timer is not None:
            self._timer.invalidate()
            self._timer = None
        elif not inside and self._timer is None and not self._closing:
            self._start_timer()

    def close(self, animate: bool = True, relayout: bool = True) -> None:
        if self._closing:
            return
        self._closing = True
        if self._timer is not None:
            self._timer.invalidate()
            self._timer = None
        self.mgr._closed(self, relayout=relayout)
        if animate:
            self._fade(0.97)
        else:
            self.destroy()

    def _fade(self, alpha: float) -> None:
        alpha -= 0.12
        if alpha <= 0 or self._gone:
            self.destroy()
            return
        self.panel.setAlphaValue_(alpha)
        _after(16, lambda: self._fade(alpha))


class _MacMoreBar(_MacWindow):
    """'+N more' bar under the stack, with Clear all."""

    def __init__(self, mgr: MacPopupManager):
        super().__init__(mgr, BASE_BAR_H)
        palette = mgr._palette
        middle = (BASE_BAR_H - 16) / 2
        self._label = _label("", (PAD_X, middle, 220, 16), 12, palette["meta"])
        self.add(self._label)
        clear = _label("Clear all", None, 12, palette["link"], bold=True)
        clear.sizeToFit()
        width = clear.frame().size.width
        x = BASE_W - PAD_X - width
        clear.setFrameOrigin_((x, middle))
        self.add(clear)
        self.clear_target = ((x - 4, 0, width + 8 + PAD_X, BASE_BAR_H), lambda: mgr._clear_stack(lambda b: True))

    def targets(self) -> list:
        return [self.clear_target]

    def set_count(self, n: int) -> None:
        self._label.setStringValue_(f"+{n} more notification{'s' if n != 1 else ''}")


# ------------------------------------------------------------------ demo

def demo(count: int = 6, seconds: float = 6) -> dict:
    """Show sample banners (stacking past MAX_VISIBLE) and report whether our app stayed in the
    background. Runs its own event loop, as the menu bar app would."""
    from . import config, icons

    ak = _appkit()
    app = ak.NSApplication.sharedApplication()
    app.setActivationPolicy_(ak.NSApplicationActivationPolicyAccessory)
    mgr = MacPopupManager(on_click=lambda url: None, sound=True, icon_images=icons.banner_icons(config.load()))
    if mgr.failed:
        return {"shown": False}
    for i, banner in enumerate(demo_banners(count)):
        _after(300 + 600 * i, lambda b=banner: mgr._queue.put(("show", b)))
    result: dict = {}

    def report():
        result.update(shown=True, visible=len(mgr._cards), waiting=len(mgr._waiting),
                      app_active=bool(app.isActive()), key_window=app.keyWindow() is not None,
                      quiet_now=macutil.quiet_now())
        _after(seconds * 1000, finish)

    def finish():
        mgr._clear(lambda b: True)
        _after(500, _stop_app)

    _after(300 + 600 * count + 1000, report)
    app.run()
    return result
