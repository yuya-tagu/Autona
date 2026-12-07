import React from "react";
import {act, fireEvent, render, screen} from "@testing-library/react";
import {TextField} from "@mui/material";
import i18n from "./i18n/config";
import {
    SpinAdornment,
    clampTo,
    useNumberGestures,
} from "./NumberSpin";

// The number field's up and down: its buttons (pressed, held, at the ends),
// the vertical drag of the mouse and the wheel of a field that has the focus.

// jsdom has no PointerEvent: the pointer's events as mouse events that carry
// the pointer's id and kind.
beforeAll(() => {
    window.PointerEvent = class extends MouseEvent {
        constructor(type, init = {}) {
            super(type, init);
            this.pointerId = init.pointerId ?? 1;
            this.pointerType = init.pointerType ?? "mouse";
        }
    };
});

beforeEach(() => {
    jest.useFakeTimers();
});

afterEach(() => {
    jest.useRealTimers();
});

function Field({start = 5, min = 0, max = 99, enabled = true, events = {},
                press}) {
    const [input, setInput] = React.useState(null);
    const [number, setNumber] = React.useState(start);
    const latest = React.useRef(number);
    latest.current = number;
    const move = (next) => {
        latest.current = next;
        setNumber(next);
    };
    useNumberGestures(input, {
        enabled, step: 1, min, max,
        current: () => latest.current,
        onWheel: move,
        onDragStart: () => events.start?.(),
        onDrag: move,
        onDragEnd: (next) => {
            move(next);
            events.end?.(next);
        },
        onDragCancel: () => events.cancel?.(),
    });
    return (
        <TextField
            value={number}
            onChange={() => undefined}
            inputRef={setInput}
            slotProps={{
                htmlInput: {"aria-label": "Num"},
                input: {endAdornment:
                    <SpinAdornment
                        label="Num"
                        onPressStart={press?.start}
                        onPressEnd={press?.end}
                        canUp={enabled && number < max}
                        canDown={enabled && number > min}
                        onStep={(direction) => move(
                            clampTo(latest.current + direction, min, max))}
                    />},
            }}
        />
    );
}

const field = () => screen.getByRole("textbox", {name: "Num"});
const up = () => screen.getByRole("button", {name: i18n.t("number_increase", {label: "Num"})});
const down = () => screen.getByRole("button", {name: i18n.t("number_decrease", {label: "Num"})});

test("a press on a button moves by one, a click from the keyboard too, a pointer's click not twice", () => {
    render(<Field/>);

    fireEvent.pointerDown(up(), {pointerType: "mouse"});
    fireEvent.pointerUp(up());
    // The click that follows a pointer's press (detail 1).
    fireEvent.click(up(), {detail: 1});
    expect(field()).toHaveValue("6");

    // Enter or Space on the focused button: a click with no pointer.
    fireEvent.click(down(), {detail: 0});
    expect(field()).toHaveValue("5");
});

test("a held button repeats after a delay, and stops when it is let go", () => {
    render(<Field/>);

    fireEvent.pointerDown(up());
    expect(field()).toHaveValue("6");
    act(() => jest.advanceTimersByTime(399));
    expect(field()).toHaveValue("6");
    act(() => jest.advanceTimersByTime(1 + 80 * 3));
    expect(field()).toHaveValue("9");
    fireEvent.pointerUp(up());
    act(() => jest.advanceTimersByTime(1000));
    expect(field()).toHaveValue("9");
});

test("a held button stops when the pointer leaves it", () => {
    render(<Field/>);

    fireEvent.pointerDown(down());
    fireEvent.pointerLeave(down());
    act(() => jest.advanceTimersByTime(1000));

    expect(field()).toHaveValue("4");
});

test("a button is disabled at its end of the range, a held one stops there", () => {
    render(<Field start={7} max={8}/>);

    fireEvent.pointerDown(up());
    act(() => jest.advanceTimersByTime(2000));

    expect(field()).toHaveValue("8");
    expect(up()).toBeDisabled();
    expect(down()).toBeEnabled();
});

test("a vertical drag of the mouse moves the number, up is plus", () => {
    const end = jest.fn();
    render(<Field events={{end}}/>);

    fireEvent.pointerDown(field(), {clientX: 50, clientY: 100, pointerType: "mouse"});
    fireEvent.pointerMove(field(), {clientX: 50, clientY: 52, pointerType: "mouse"});
    expect(field()).toHaveValue("9");
    fireEvent.pointerMove(field(), {clientX: 50, clientY: 136, pointerType: "mouse"});
    expect(field()).toHaveValue("2");
    expect(end).not.toHaveBeenCalled();
    fireEvent.pointerUp(field(), {clientX: 50, clientY: 136, pointerType: "mouse"});

    expect(end).toHaveBeenCalledWith(2);
});

test("a drag cancelled by the system is told, and a small move is no drag", () => {
    const cancel = jest.fn();
    const start = jest.fn();
    render(<Field events={{cancel, start}}/>);

    fireEvent.pointerDown(field(), {clientX: 50, clientY: 100});
    fireEvent.pointerMove(field(), {clientX: 50, clientY: 97});
    expect(start).not.toHaveBeenCalled();
    fireEvent.pointerMove(field(), {clientX: 50, clientY: 60});
    expect(start).toHaveBeenCalledTimes(1);
    fireEvent.pointerCancel(field());

    expect(cancel).toHaveBeenCalledTimes(1);
});

test("a touch, a drag that starts sideways, and a field that is not enabled move nothing", () => {
    const {rerender} = render(<Field/>);

    fireEvent.pointerDown(field(), {clientY: 100, pointerType: "touch"});
    fireEvent.pointerMove(field(), {clientY: 40, pointerType: "touch"});
    fireEvent.pointerUp(field(), {clientY: 40, pointerType: "touch"});
    fireEvent.pointerDown(field(), {clientX: 50, clientY: 100});
    fireEvent.pointerMove(field(), {clientX: 80, clientY: 100});
    fireEvent.pointerMove(field(), {clientX: 80, clientY: 40});
    fireEvent.pointerUp(field(), {clientX: 80, clientY: 40});
    expect(field()).toHaveValue("5");

    rerender(<Field enabled={false}/>);
    fireEvent.pointerDown(field(), {clientX: 50, clientY: 100});
    fireEvent.pointerMove(field(), {clientX: 50, clientY: 40});
    fireEvent.pointerUp(field(), {clientX: 50, clientY: 40});
    expect(field()).toHaveValue("5");
});

test("the wheel moves the number only while the field has the focus", () => {
    render(<Field/>);

    // Not focused: the page's to scroll.
    expect(fireEvent.wheel(field(), {deltaY: -100})).toBe(true);
    expect(field()).toHaveValue("5");

    act(() => field().focus());
    expect(fireEvent.wheel(field(), {deltaY: -100})).toBe(false);
    expect(field()).toHaveValue("6");
    fireEvent.wheel(field(), {deltaY: 100});
    fireEvent.wheel(field(), {deltaY: 100});
    expect(field()).toHaveValue("4");
    // A trackpad's small deltas add up.
    fireEvent.wheel(field(), {deltaY: -40});
    fireEvent.wheel(field(), {deltaY: -40});
    expect(field()).toHaveValue("4");
    fireEvent.wheel(field(), {deltaY: -40});
    expect(field()).toHaveValue("5");
});

// A wheel event as QtWebEngine makes it: -60 for a notch, 120 in wheelDeltaY.
function wheelEvent(target, init, wheelDeltaY) {
    const event = new WheelEvent("wheel", {bubbles: true, cancelable: true,
                                           ...init});
    if (wheelDeltaY !== undefined) {
        Object.defineProperty(event, "wheelDeltaY", {value: wheelDeltaY});
    }
    act(() => {
        target.dispatchEvent(event);
    });
    return event;
}

test("a notch of QtWebEngine's wheel is one, in both directions", () => {
    render(<Field/>);
    act(() => field().focus());

    wheelEvent(field(), {deltaY: -60}, 120);
    expect(field()).toHaveValue("6");
    wheelEvent(field(), {deltaY: 60}, -120);
    expect(field()).toHaveValue("5");
    wheelEvent(field(), {deltaY: 60}, -120);
    expect(field()).toHaveValue("4");
    wheelEvent(field(), {deltaY: -60}, 120);
    expect(field()).toHaveValue("5");
});

test("Ctrl and the wheel is the browser's zoom: left alone", () => {
    render(<Field/>);
    act(() => field().focus());

    const event = wheelEvent(field(), {deltaY: -100, ctrlKey: true});

    expect(event.defaultPrevented).toBe(false);
    expect(field()).toHaveValue("5");
});

test("a drag of a field that is turned off in the middle is let go", () => {
    const end = jest.fn();
    const cancel = jest.fn();
    const {rerender} = render(<Field events={{end, cancel}}/>);

    fireEvent.pointerDown(field(), {clientX: 50, clientY: 100});
    fireEvent.pointerMove(field(), {clientX: 50, clientY: 60});
    expect(field()).toHaveValue("8");
    rerender(<Field events={{end, cancel}} enabled={false}/>);
    fireEvent.pointerMove(field(), {clientX: 50, clientY: 20});
    fireEvent.pointerUp(field(), {clientX: 50, clientY: 20});

    expect(end).not.toHaveBeenCalled();
    expect(cancel).not.toHaveBeenCalled();
});

function counted() {
    return {start: jest.fn(), end: jest.fn()};
}

test("a press is told once at its start and once at its end, however it ends", () => {
    const press = counted();
    render(<Field press={press}/>);

    fireEvent.pointerDown(up(), {pointerType: "mouse"});
    expect(press.start).toHaveBeenCalledTimes(1);
    expect(press.end).not.toHaveBeenCalled();
    fireEvent.pointerUp(up(), {pointerType: "mouse"});
    fireEvent.pointerLeave(up());
    expect(press.end).toHaveBeenCalledTimes(1);

    fireEvent.pointerDown(down(), {pointerType: "mouse"});
    fireEvent.pointerCancel(down());
    fireEvent.pointerLeave(down());
    expect(press.start).toHaveBeenCalledTimes(2);
    expect(press.end).toHaveBeenCalledTimes(2);
});

test("a press that reaches the end of the range ends there", () => {
    const press = counted();
    render(<Field press={press} start={98} max={99}/>);

    fireEvent.pointerDown(up(), {pointerType: "mouse"});
    expect(press.end).toHaveBeenCalledTimes(1);
    expect(up()).toBeDisabled();
});

test("a press that is unmounted is ended", () => {
    const press = counted();
    const {unmount} = render(<Field press={press}/>);

    fireEvent.pointerDown(up(), {pointerType: "mouse"});
    unmount();

    expect(press.end).toHaveBeenCalledTimes(1);
});

test("a touch steps when it is let go, not when the system takes it", () => {
    const press = counted();
    render(<Field press={press}/>);

    fireEvent.pointerDown(up(), {pointerType: "touch"});
    expect(field()).toHaveValue("5");
    fireEvent.pointerUp(up(), {pointerType: "touch"});
    fireEvent.click(up(), {detail: 1});
    expect(field()).toHaveValue("6");

    // A scroll that began on the button.
    fireEvent.pointerDown(up(), {pointerType: "touch"});
    fireEvent.pointerCancel(up(), {pointerType: "touch"});
    // A finger that slid off.
    fireEvent.pointerDown(up(), {pointerType: "touch"});
    fireEvent.pointerLeave(up(), {pointerType: "touch"});
    act(() => jest.advanceTimersByTime(1000));
    expect(field()).toHaveValue("6");
    expect(press.start).toHaveBeenCalledTimes(3);
    expect(press.end).toHaveBeenCalledTimes(3);
});

test("a touch that is held steps from the hold on, and not again when it is let go", () => {
    render(<Field/>);

    fireEvent.pointerDown(up(), {pointerType: "touch"});
    act(() => jest.advanceTimersByTime(399));
    expect(field()).toHaveValue("5");
    act(() => jest.advanceTimersByTime(1));
    expect(field()).toHaveValue("6");
    act(() => jest.advanceTimersByTime(160));
    expect(field()).toHaveValue("8");
    fireEvent.pointerUp(up(), {pointerType: "touch"});
    expect(field()).toHaveValue("8");
});
