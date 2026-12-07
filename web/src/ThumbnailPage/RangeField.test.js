import React from "react";
import {act, fireEvent, render, screen} from "@testing-library/react";
import i18n from "../i18n/config";
import {RangeField, SPIN_SEND_MS} from "./Cards";

// RangeField's number moved by its up and down buttons, a drag and the
// wheel: when it is sent, and what a value that comes meanwhile does to it.

jest.mock("../ScoreboardPage/Feedback", () => ({showSnackbar: jest.fn()}));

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

function Harness({value = 1, send, readOnly = false}) {
    return (
        <RangeField label="Rank" value={value} range={[1, 99]} send={send}
                    percent={false} step={1} readOnly={readOnly}/>
    );
}

const input = () => screen.getByLabelText("Rank", {selector: "input"});
const up = () => screen.getByRole("button", {name: i18n.t("number_increase", {label: "Rank"})});
const down = () => screen.getByRole("button", {name: i18n.t("number_decrease", {label: "Rank"})});

function press(button) {
    fireEvent.pointerDown(button, {pointerType: "mouse"});
    fireEvent.pointerUp(button, {pointerType: "mouse"});
}

function later(ms) {
    act(() => jest.advanceTimersByTime(ms));
}

function sender() {
    return jest.fn(() => Promise.resolve());
}

test("a held button sends once, after it is let go", () => {
    const send = sender();
    render(<Harness send={send}/>);

    fireEvent.pointerDown(up());
    // The press, then 400 ms, then a step every 80.
    later(400 + 80 * 3);
    expect(input()).toHaveValue("5");
    // Held for longer than the wait (7 more steps): nothing sent meanwhile.
    later(SPIN_SEND_MS * 2);
    expect(input()).toHaveValue("12");
    expect(send).not.toHaveBeenCalled();
    fireEvent.pointerUp(up());
    later(SPIN_SEND_MS - 1);
    expect(send).not.toHaveBeenCalled();
    later(1);

    expect(send).toHaveBeenCalledTimes(1);
    expect(send).toHaveBeenCalledWith(12);
});

test("a read-only field drops what waits", () => {
    const send = sender();
    const {rerender} = render(<Harness send={send}/>);

    press(up());
    rerender(<Harness send={send} readOnly/>);
    later(SPIN_SEND_MS * 2);

    expect(send).not.toHaveBeenCalled();
    expect(input()).toHaveValue("1");
});

test("a value that comes while a move waits does not overwrite it", () => {
    const send = sender();
    const {rerender} = render(<Harness send={send}/>);

    press(up());
    rerender(<Harness send={send} value={7}/>);
    expect(input()).toHaveValue("2");
    later(SPIN_SEND_MS);

    expect(send).toHaveBeenCalledWith(2);
});

test("a field that has the focus and nothing unsent shows a value that comes", () => {
    const send = sender();
    const {rerender} = render(<Harness send={send}/>);
    act(() => input().focus());

    rerender(<Harness send={send} value={5}/>);

    expect(input()).toHaveValue("5");
});

test("a drag cancelled by the system sends nothing and puts the number back", () => {
    const send = sender();
    render(<Harness send={send} value={3}/>);

    fireEvent.pointerDown(input(), {clientX: 50, clientY: 100});
    fireEvent.pointerMove(input(), {clientX: 50, clientY: 60});
    expect(input()).toHaveValue("6");
    fireEvent.pointerCancel(input());
    later(SPIN_SEND_MS * 2);

    expect(input()).toHaveValue("3");
    expect(send).not.toHaveBeenCalled();
});

test("a drag that is let go sends once and leaves the field", () => {
    const send = sender();
    render(<Harness send={send} value={3}/>);
    act(() => input().focus());

    fireEvent.pointerDown(input(), {clientX: 50, clientY: 100});
    fireEvent.pointerMove(input(), {clientX: 50, clientY: 60});
    expect(send).not.toHaveBeenCalled();
    fireEvent.pointerUp(input(), {clientX: 50, clientY: 60});

    expect(send).toHaveBeenCalledTimes(1);
    expect(send).toHaveBeenCalledWith(6);
    expect(input()).not.toHaveFocus();
});

test("a key pressed outside the field sends what waits at once", () => {
    const send = sender();
    render(<Harness send={send}/>);

    press(up());
    fireEvent.keyDown(document.body, {key: "a"});

    expect(send).toHaveBeenCalledWith(2);
    later(SPIN_SEND_MS * 2);
    expect(send).toHaveBeenCalledTimes(1);
});

test("a press that is held while Enter is pressed sends at once", () => {
    const send = sender();
    render(<Harness send={send}/>);

    fireEvent.pointerDown(up());
    fireEvent.keyDown(input(), {key: "Enter"});

    expect(send).toHaveBeenCalledWith(2);
    fireEvent.pointerUp(up());
});

test("a field that goes with a button held sends what it was moved to", () => {
    const send = sender();
    const {unmount} = render(<Harness send={send}/>);

    fireEvent.pointerDown(up());
    unmount();
    later(SPIN_SEND_MS * 3);

    expect(send).toHaveBeenCalledTimes(1);
    expect(send).toHaveBeenCalledWith(2);
});

test("moved and put back before the answer is drawn is sent again", () => {
    const send = sender();
    render(<Harness send={send}/>);

    press(up());
    later(SPIN_SEND_MS);
    press(down());
    later(SPIN_SEND_MS);

    expect(send.mock.calls.map(([number]) => number)).toEqual([2, 1]);
});

test("answers that are slow do not take the number back, and a move to an earlier one is sent", async () => {
    const answers = [];
    const send = jest.fn(() => new Promise((resolve) => {
        answers.push(resolve);
    }));
    const {rerender} = render(<Harness send={send} value={2}/>);

    press(up());
    later(SPIN_SEND_MS);
    press(up());
    later(SPIN_SEND_MS);
    expect(send.mock.calls.map(([number]) => number)).toEqual([3, 4]);

    // The answer to 3 first: not drawn while 4 is out.
    rerender(<Harness send={send} value={3}/>);
    expect(input()).toHaveValue("4");
    press(down());
    expect(input()).toHaveValue("3");
    later(SPIN_SEND_MS);
    expect(send.mock.calls.map(([number]) => number)).toEqual([3, 4, 3]);

    await act(async () => {
        answers.forEach((resolve) => resolve());
    });
    rerender(<Harness send={send} value={3}/>);
    expect(input()).toHaveValue("3");
});

test("when the last answer is in, a value that none of the sends made is shown", async () => {
    const answers = [];
    const send = jest.fn(() => new Promise((resolve) => {
        answers.push(resolve);
    }));
    const {rerender} = render(<Harness send={send} value={2}/>);

    press(up());
    later(SPIN_SEND_MS);
    // Someone else's change comes meanwhile.
    rerender(<Harness send={send} value={9}/>);
    expect(input()).toHaveValue("3");
    await act(async () => {
        answers[0]();
    });

    expect(input()).toHaveValue("9");
});
