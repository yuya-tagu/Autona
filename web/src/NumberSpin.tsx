import React from "react";
import {Box, ButtonBase, InputAdornment} from "@mui/material";
import {ArrowDropDown, ArrowDropUp} from "@mui/icons-material";
import i18n from "./i18n/config";

// Up and down for a number field, in place: a pair of buttons at the field's
// right end (always shown), a vertical drag with the mouse, and the wheel
// while the field has the focus. The fields keep their typing; these only
// move the number by `step`. How a move is sent is the field's own (the
// Result page's fields wait a moment for more, the TOP8 table stages it).

// Held, a button repeats after HOLD_DELAY_MS, every HOLD_INTERVAL_MS.
const HOLD_DELAY_MS = 400;
const HOLD_INTERVAL_MS = 80;
// A drag starts after this many pixels up or down, and goes one step per
// DRAG_PX_PER_STEP.
const DRAG_START_PX = 4;
const DRAG_PX_PER_STEP = 12;
// One wheel notch in pixels (Chromium's deltaY for a mouse wheel is 100).
const NOTCH_PX = 100;

export function clampTo(number: number, min: number, max: number): number {
    return Math.min(max, Math.max(min, number));
}

// A press is told to the field (onPressStart, then onPressEnd, once each per
// press, however it ends): the field sends nothing while a button is held.
// A mouse or a pen steps at the press and repeats when it is held. A touch
// may be the start of a scroll: it steps when it is let go (never when the
// system cancels it or it leaves), or, held, from the moment the hold counts.
function SpinButton({direction, label, disabled, onStep, onPressStart,
                     onPressEnd}: {
    direction: 1 | -1;
    label: string;
    disabled: boolean;
    onStep: (direction: 1 | -1) => void;
    onPressStart?: () => void;
    onPressEnd?: () => void;
}) {
    const timers = React.useRef<{
        delay?: ReturnType<typeof setTimeout>;
        repeat?: ReturnType<typeof setInterval>;
    }>({});
    const step = React.useRef(onStep);
    step.current = onStep;
    const told = React.useRef({onPressStart, onPressEnd});
    told.current = {onPressStart, onPressEnd};
    const pressing = React.useRef(false);
    // A touch that is held long enough to repeat has stepped already.
    const held = React.useRef(false);

    const stop = React.useCallback(() => {
        clearTimeout(timers.current.delay);
        clearInterval(timers.current.repeat);
        timers.current = {};
        held.current = false;
        if (pressing.current) {
            pressing.current = false;
            told.current.onPressEnd?.();
        }
    }, []);

    // A button that is disabled (the end of the range) hears no release.
    React.useEffect(() => {
        if (disabled) {
            stop();
        }
    }, [disabled, stop]);
    React.useEffect(() => stop, [stop]);

    return (
        <ButtonBase
            tabIndex={-1}
            disabled={disabled}
            aria-label={i18n.t(direction === 1 ? "number_increase"
                                                : "number_decrease", {label})}
            onPointerDown={(event) => {
                if (event.pointerType === "mouse" && event.button !== 0) {
                    return;
                }
                stop();
                pressing.current = true;
                told.current.onPressStart?.();
                const touch = event.pointerType === "touch";
                if (!touch) {
                    step.current(direction);
                }
                timers.current.delay = setTimeout(() => {
                    held.current = true;
                    if (touch) {
                        step.current(direction);
                    }
                    timers.current.repeat = setInterval(
                        () => step.current(direction), HOLD_INTERVAL_MS);
                }, HOLD_DELAY_MS);
            }}
            onPointerUp={(event) => {
                if (event.pointerType === "touch" && pressing.current
                    && !held.current) {
                    step.current(direction);
                }
                stop();
            }}
            onPointerLeave={stop}
            onPointerCancel={stop}
            // The field keeps the focus (and its typing) through a press.
            onMouseDown={(event) => event.preventDefault()}
            // A click with no pointer behind it (Enter, Space): a pointer's
            // own click came after its press, which has stepped already.
            onClick={(event) => {
                if (event.detail === 0) {
                    step.current(direction);
                }
            }}
            sx={{
                flex: 1,
                minHeight: 0,
                width: 20,
                color: "text.secondary",
                borderLeft: 1,
                borderColor: "divider",
                touchAction: "manipulation",
                userSelect: "none",
                WebkitTouchCallout: "none",
                "@media (pointer: coarse)": {width: 32},
                "&:hover": {backgroundColor: "action.hover"},
                "&.Mui-disabled": {color: "text.disabled"},
                // The icon is taller than its arrow: two of them would make the
                // field taller than the ones beside it.
                "& svg": {fontSize: 20, marginY: "-4px"},
            }}
        >
            {direction === 1 ? <ArrowDropUp/> : <ArrowDropDown/>}
        </ButtonBase>
    );
}

// The buttons, as a field's end adornment: the field's height is not changed
// (the two share it).
export function SpinAdornment({label, canUp, canDown, onStep, onPressStart,
                               onPressEnd}: {
    label: string;
    canUp: boolean;
    canDown: boolean;
    onStep: (direction: 1 | -1) => void;
    onPressStart?: () => void;
    onPressEnd?: () => void;
}) {
    return (
        <InputAdornment
            position="end"
            sx={{alignSelf: "stretch", height: "auto", maxHeight: "none",
                 margin: 0}}
        >
            <Box sx={{display: "flex", flexDirection: "column",
                      alignSelf: "stretch"}}>
                <SpinButton direction={1} label={label} disabled={!canUp}
                            onStep={onStep} onPressStart={onPressStart}
                            onPressEnd={onPressEnd}/>
                <SpinButton direction={-1} label={label} disabled={!canDown}
                            onStep={onStep} onPressStart={onPressStart}
                            onPressEnd={onPressEnd}/>
            </Box>
        </InputAdornment>
    );
}

// The field's sx for the adornment: the buttons flush to the right edge, the
// number's padding tight so that three digits fit in a narrow field.
export function spinFieldSx(enabled: boolean) {
    return {
        "& .MuiInputBase-root": {paddingRight: 0, overflow: "hidden"},
        "& .MuiInputBase-input": {paddingLeft: "8px", paddingRight: "4px",
                                  cursor: enabled ? "ns-resize" : undefined},
    };
}

export interface GestureOptions {
    // False for a field that is read-only or disabled: nothing moves.
    enabled: boolean;
    step: number;
    min: number;
    max: number;
    // The number a gesture starts from (what the field shows).
    current: () => number;
    // The wheel moved it (a notch, or what trackpad deltas add up to).
    onWheel: (next: number) => void;
    // A drag began (before its first onDrag).
    onDragStart?: () => void;
    // A drag is at this number.
    onDrag: (next: number) => void;
    // The mouse was let go: the drag ended at this number.
    onDragEnd: (next: number) => void;
    // The drag was cancelled by the system: back to what it began from.
    onDragCancel: () => void;
}

// The vertical drag (mouse and pen: up is plus; a touch is the page's to
// scroll) and the wheel (only while the field has the focus, or scrolling a
// list of fields past the pointer would change them) on an input element.
export function useNumberGestures(
    input: HTMLInputElement | null, options: GestureOptions) {
    const latest = React.useRef(options);
    latest.current = options;

    React.useEffect(() => {
        if (!input) {
            return undefined;
        }
        let press: {id: number; x: number; y: number; from: number;
                    mode: "waiting" | "drag" | "text"} | null = null;
        let carried = 0;
        const target = (from: number, event: PointerEvent) => {
            const {step, min, max} = latest.current;
            const steps = Math.trunc((press!.y - event.clientY)
                                     / DRAG_PX_PER_STEP);
            return clampTo(from + steps * step, min, max);
        };

        const onDown = (event: PointerEvent) => {
            if (!latest.current.enabled || event.button !== 0
                || (event.pointerType !== "mouse"
                    && event.pointerType !== "pen")) {
                return;
            }
            press = {id: event.pointerId, x: event.clientX, y: event.clientY,
                     from: latest.current.current(), mode: "waiting"};
        };
        const onMove = (event: PointerEvent) => {
            if (!press || event.pointerId !== press.id) {
                return;
            }
            // Turned off meanwhile (read-only, disabled): the press is let go.
            if (!latest.current.enabled) {
                press = null;
                return;
            }
            if (press.mode === "waiting") {
                const across = Math.abs(event.clientX - press.x);
                const down = Math.abs(event.clientY - press.y);
                if (Math.max(across, down) < DRAG_START_PX) {
                    return;
                }
                // A drag that starts sideways is a text selection's.
                if (across > down) {
                    press.mode = "text";
                    return;
                }
                press.mode = "drag";
                try {
                    input.setPointerCapture(event.pointerId);
                } catch {
                    // No capture (a synthetic pointer): the drag goes on.
                }
                latest.current.onDragStart?.();
            }
            if (press.mode === "drag") {
                // The press began a selection of the number: not drawn.
                const end = input.selectionEnd ?? 0;
                try {
                    input.setSelectionRange(end, end);
                } catch {
                    // Not an input that has a selection.
                }
                latest.current.onDrag(target(press.from, event));
            }
        };
        const onUp = (event: PointerEvent) => {
            if (!press || event.pointerId !== press.id) {
                return;
            }
            const done = press;
            press = null;
            if (!latest.current.enabled) {
                return;
            }
            if (done.mode === "drag") {
                const {step, min, max} = latest.current;
                const steps = Math.trunc((done.y - event.clientY)
                                         / DRAG_PX_PER_STEP);
                latest.current.onDragEnd(
                    clampTo(done.from + steps * step, min, max));
            }
        };
        const onCancel = (event: PointerEvent) => {
            if (!press || event.pointerId !== press.id) {
                return;
            }
            const done = press;
            press = null;
            if (done.mode === "drag") {
                latest.current.onDragCancel();
            }
        };
        const onWheel = (event: WheelEvent) => {
            // Ctrl + wheel is the browser's zoom.
            if (event.ctrlKey || !latest.current.enabled
                || input.ownerDocument.activeElement !== input) {
                return;
            }
            event.preventDefault();
            if (event.deltaY === 0) {
                return;
            }
            // A notch is 120 in wheelDeltaY wherever it is given (QtWebEngine
            // has deltaY -60 for it, Chromium -100); a trackpad's small
            // deltas add up to a notch.
            const legacy = (event as WheelEvent & {wheelDeltaY?: number})
                .wheelDeltaY;
            const notches = typeof legacy === "number" && legacy !== 0
                ? -legacy / 120
                : event.deltaMode === 0 ? event.deltaY / NOTCH_PX
                : event.deltaMode === 1 ? event.deltaY / 3 : event.deltaY * 5;
            if (carried !== 0 && Math.sign(carried) !== Math.sign(notches)) {
                carried = 0;
            }
            carried += notches;
            const whole = Math.trunc(Math.round(carried * 1e6) / 1e6);
            if (whole === 0) {
                return;
            }
            carried -= whole;
            const {step, min, max} = latest.current;
            // Wheel up is plus.
            latest.current.onWheel(
                clampTo(latest.current.current() - whole * step, min, max));
        };

        input.addEventListener("pointerdown", onDown);
        input.addEventListener("pointermove", onMove);
        input.addEventListener("pointerup", onUp);
        input.addEventListener("pointercancel", onCancel);
        // Not passive: the page must not scroll under a turned field.
        input.addEventListener("wheel", onWheel, {passive: false});
        return () => {
            input.removeEventListener("pointerdown", onDown);
            input.removeEventListener("pointermove", onMove);
            input.removeEventListener("pointerup", onUp);
            input.removeEventListener("pointercancel", onCancel);
            input.removeEventListener("wheel", onWheel);
        };
    }, [input]);
}
