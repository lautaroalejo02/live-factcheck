/**
 * The floating host element: a fixed-position box with a closed shadow root, kept
 * inside the viewport, persisted in `chrome.storage.local`, and carried into the
 * fullscreen element so it stays over a fullscreen video. No React here.
 */

const TAG = "live-factcheck-overlay";
const MARGIN = 12;
const POSITION_KEY = "overlay.position";
const COLLAPSED_KEY = "overlay.collapsed";
const DRAG_THRESHOLD_PX = 3;

interface Point {
  x: number;
  y: number;
}

export interface StoredLayout {
  position: Point | null;
  collapsed: boolean;
}

function isPoint(value: unknown): value is Point {
  return (
    typeof value === "object" &&
    value !== null &&
    typeof (value as Point).x === "number" &&
    typeof (value as Point).y === "number"
  );
}

export async function loadLayout(): Promise<StoredLayout> {
  try {
    const stored = await chrome.storage.local.get([POSITION_KEY, COLLAPSED_KEY]);
    const position = stored[POSITION_KEY];
    return { position: isPoint(position) ? position : null, collapsed: stored[COLLAPSED_KEY] === true };
  } catch {
    return { position: null, collapsed: false };
  }
}

function save(values: Record<string, unknown>): void {
  try {
    void chrome.storage.local.set(values).catch(() => undefined);
  } catch {
    // The extension context is gone; the layout simply is not remembered.
  }
}

export class OverlayHost {
  readonly element: HTMLElement;
  readonly mount: HTMLElement;
  private readonly shadow: ShadowRoot;
  private position: Point | null;
  private readonly onResize = () => this.clamp();
  private readonly onFullscreen = () => this.followFullscreen();
  private readonly observer: ResizeObserver;

  constructor(css: string, layout: StoredLayout) {
    this.position = layout.position;
    this.element = document.createElement(TAG);
    const style = this.element.style;
    // Inline and important, so page CSS cannot move or hide the box.
    style.setProperty("position", "fixed", "important");
    style.setProperty("z-index", "2147483647", "important");
    style.setProperty("inset", "auto", "important");
    style.setProperty("display", "block", "important");
    style.setProperty("margin", "0", "important");
    // Closed: page scripts cannot reach into the widget.
    this.shadow = this.element.attachShadow({ mode: "closed" });
    const sheet = document.createElement("style");
    sheet.textContent = css;
    this.mount = document.createElement("div");
    this.mount.className = "lfc-root";
    this.shadow.append(sheet, this.mount);
    // Keys typed in the widget must not reach page shortcuts (a video player's "k" or "f").
    for (const type of ["keydown", "keyup", "keypress"]) {
      this.mount.addEventListener(type, (event) => event.stopPropagation());
    }
    this.observer = new ResizeObserver(() => this.clamp());
  }

  attach(): void {
    this.parentFor().append(this.element);
    this.observer.observe(this.element);
    window.addEventListener("resize", this.onResize);
    document.addEventListener("fullscreenchange", this.onFullscreen);
    this.clamp();
  }

  destroy(): void {
    this.observer.disconnect();
    window.removeEventListener("resize", this.onResize);
    document.removeEventListener("fullscreenchange", this.onFullscreen);
    this.element.remove();
  }

  get visible(): boolean {
    return this.element.style.getPropertyValue("display") !== "none";
  }

  setVisible(visible: boolean): void {
    this.element.style.setProperty("display", visible ? "block" : "none", "important");
    if (visible) {
      this.clamp();
    }
  }

  setCollapsed(collapsed: boolean): void {
    save({ [COLLAPSED_KEY]: collapsed });
  }

  /**
   * Drag the box from a pointerdown on a handle. Resolves to true when the pointer
   * moved, so a click on a handle that doubles as a button can be told apart.
   */
  drag(event: PointerEvent, handle: HTMLElement): Promise<boolean> {
    const box = this.element.getBoundingClientRect();
    const origin = { x: box.left, y: box.top };
    const start = { x: event.clientX, y: event.clientY };
    let moved = false;
    handle.setPointerCapture(event.pointerId);
    return new Promise((resolve) => {
      const move = (next: PointerEvent) => {
        const dx = next.clientX - start.x;
        const dy = next.clientY - start.y;
        if (!moved && Math.hypot(dx, dy) < DRAG_THRESHOLD_PX) {
          return;
        }
        moved = true;
        this.place({ x: origin.x + dx, y: origin.y + dy });
      };
      const end = () => {
        handle.removeEventListener("pointermove", move);
        handle.removeEventListener("pointerup", end);
        handle.removeEventListener("pointercancel", end);
        if (moved && this.position) {
          save({ [POSITION_KEY]: this.position });
        }
        resolve(moved);
      };
      handle.addEventListener("pointermove", move);
      handle.addEventListener("pointerup", end);
      handle.addEventListener("pointercancel", end);
    });
  }

  private viewport(): { width: number; height: number } {
    // `clientWidth` leaves out the page scrollbar; a fullscreen element has none.
    const root = document.documentElement;
    return document.fullscreenElement
      ? { width: window.innerWidth, height: window.innerHeight }
      : { width: root.clientWidth || window.innerWidth, height: root.clientHeight || window.innerHeight };
  }

  private place(point: Point): void {
    const { width, height } = this.viewport();
    const box = this.element.getBoundingClientRect();
    const maxX = Math.max(MARGIN, width - box.width - MARGIN);
    const maxY = Math.max(MARGIN, height - box.height - MARGIN);
    this.position = {
      x: Math.round(Math.min(Math.max(point.x, MARGIN), maxX)),
      y: Math.round(Math.min(Math.max(point.y, MARGIN), maxY)),
    };
    const style = this.element.style;
    style.removeProperty("right");
    style.setProperty("left", `${this.position.x}px`, "important");
    style.setProperty("top", `${this.position.y}px`, "important");
  }

  /**
   * Keep the box inside the viewport. With no saved spot it is anchored top right in
   * CSS, so it needs no measuring and a later, wider window still starts top right.
   */
  private clamp(): void {
    if (!this.visible) {
      return;
    }
    if (!this.position) {
      const style = this.element.style;
      style.removeProperty("left");
      style.setProperty("right", `${MARGIN}px`, "important");
      style.setProperty("top", `${MARGIN}px`, "important");
      return;
    }
    // Before React renders the box is empty, and clamping an empty box would park it
    // off screen. Put it at the saved spot now; the resize observer clamps it once sized.
    const box = this.element.getBoundingClientRect();
    if (box.width === 0 && box.height === 0) {
      const style = this.element.style;
      style.removeProperty("right");
      style.setProperty("left", `${this.position.x}px`, "important");
      style.setProperty("top", `${this.position.y}px`, "important");
      return;
    }
    this.place(this.position);
  }

  private parentFor(): Element {
    const fullscreen = document.fullscreenElement;
    // A fullscreen <video> renders no children, so the box cannot follow it there.
    if (fullscreen && !(fullscreen instanceof HTMLVideoElement)) {
      return fullscreen;
    }
    return document.documentElement;
  }

  private followFullscreen(): void {
    const parent = this.parentFor();
    if (this.element.parentNode !== parent) {
      parent.append(this.element);
    }
    this.clamp();
  }
}
