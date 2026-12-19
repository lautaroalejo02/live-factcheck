/**
 * The floating host element: a fixed-position box with a closed shadow root, kept
 * inside the viewport, persisted in `chrome.storage.local`, and carried into the
 * fullscreen element so it stays over a fullscreen video. No React here.
 */

const TAG = "live-factcheck-overlay";
/** Distance the box keeps from every viewport edge. */
const MARGIN = 8;
/** Where the box starts when nothing is saved: 3vw from the right, 14dvh from the top. */
const DEFAULT_RIGHT = "max(8px, 3vw)";
const DEFAULT_TOP = "max(8px, 14dvh)";
/** An edge anchor from a collapse or expand only applies to the resize it caused. */
const ANCHOR_TTL_MS = 600;
const POSITION_KEY = "overlay.position";
const COLLAPSED_KEY = "overlay.collapsed";
const DRAG_THRESHOLD_PX = 3;

interface Point {
  x: number;
  y: number;
}

interface Box {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

/** The box before a collapse or expand, and the screen edges it was nearest to. */
interface Anchor {
  box: Box;
  right: boolean;
  bottom: boolean;
  at: number;
}

function toBox(rect: DOMRect): Box {
  return { left: rect.left, top: rect.top, right: rect.right, bottom: rect.bottom };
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
  /** Where the box was after the last clamp, to keep an edge fixed when its width changes. */
  private last: Box | null = null;
  private anchor: Anchor | null = null;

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
    // Size is about to change. Remember which screen corner the box is nearest to, so the
    // pill (or the card) grows from and shrinks to that corner instead of the top left.
    const rect = this.element.getBoundingClientRect();
    if (rect.width === 0 && rect.height === 0) {
      return;
    }
    const { width, height } = this.viewport();
    this.anchor = {
      box: toBox(rect),
      right: rect.left + rect.width / 2 > width / 2,
      bottom: rect.top + rect.height / 2 > height / 2,
      at: performance.now(),
    };
  }

  /** Move the box by a keyboard step and remember where it ended up. */
  nudge(dx: number, dy: number): void {
    const box = this.element.getBoundingClientRect();
    this.place({ x: box.left + dx, y: box.top + dy });
    if (this.position) {
      save({ [POSITION_KEY]: this.position });
    }
  }

  /**
   * Drag the box from a pointerdown on a handle. Resolves to true when the pointer
   * moved. Pointer capture is released on pointerup, pointercancel, or when the browser
   * takes it away.
   */
  drag(event: PointerEvent, handle: HTMLElement): Promise<boolean> {
    const box = this.element.getBoundingClientRect();
    const origin = { x: box.left, y: box.top };
    const start = { x: event.clientX, y: event.clientY };
    let moved = false;
    this.anchor = null;
    try {
      handle.setPointerCapture(event.pointerId);
    } catch {
      // The pointer is already gone; the listeners below simply never fire.
    }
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
        handle.removeEventListener("lostpointercapture", end);
        if (handle.hasPointerCapture(event.pointerId)) {
          handle.releasePointerCapture(event.pointerId);
        }
        if (moved && this.position) {
          save({ [POSITION_KEY]: this.position });
        }
        resolve(moved);
      };
      handle.addEventListener("pointermove", move);
      handle.addEventListener("pointerup", end);
      handle.addEventListener("pointercancel", end);
      handle.addEventListener("lostpointercapture", end);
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
    this.last = {
      left: this.position.x,
      top: this.position.y,
      right: this.position.x + box.width,
      bottom: this.position.y + box.height,
    };
  }

  /**
   * Keep the box inside the viewport, and keep it anchored when its size changes. After
   * a collapse or expand the box holds the screen corner it was nearest to. After any
   * other width change (a longer status label, say) it holds the nearer side edge. With
   * no saved spot it sits top right in CSS, so a later, wider window still starts there.
   */
  private clamp(): void {
    if (!this.visible) {
      return;
    }
    const style = this.element.style;
    const box = this.element.getBoundingClientRect();
    const empty = box.width === 0 && box.height === 0;
    if (!this.position) {
      style.removeProperty("left");
      style.setProperty("right", DEFAULT_RIGHT, "important");
      style.setProperty("top", DEFAULT_TOP, "important");
      if (empty) {
        return;
      }
      const anchor = this.takeAnchor(box);
      const { width, height } = this.viewport();
      const outside =
        box.left < MARGIN || box.top < MARGIN || box.right > width - MARGIN || box.bottom > height - MARGIN;
      if (anchor) {
        this.place(this.anchored(anchor, box));
        save({ [POSITION_KEY]: this.position });
      } else if (outside) {
        this.place({ x: box.left, y: box.top });
      } else {
        this.last = toBox(box);
      }
      return;
    }
    // Before React renders the box is empty, and clamping an empty box would park it
    // off screen. Put it at the saved spot now; the resize observer clamps it once sized.
    if (empty) {
      style.removeProperty("right");
      style.setProperty("left", `${this.position.x}px`, "important");
      style.setProperty("top", `${this.position.y}px`, "important");
      return;
    }
    const anchor = this.takeAnchor(box);
    if (anchor) {
      this.place(this.anchored(anchor, box));
      save({ [POSITION_KEY]: this.position });
      return;
    }
    const previous = this.last;
    if (previous && Math.abs(previous.right - previous.left - box.width) > 0.5) {
      const { width } = this.viewport();
      const nearRight = previous.left + (previous.right - previous.left) / 2 > width / 2;
      this.place({ x: nearRight ? previous.right - box.width : previous.left, y: box.top });
      save({ [POSITION_KEY]: this.position });
      return;
    }
    this.place({ x: this.position.x, y: this.position.y });
  }

  /** The pending collapse or expand anchor, once the box has actually changed size. */
  private takeAnchor(box: DOMRect): Anchor | null {
    const anchor = this.anchor;
    if (!anchor) {
      return null;
    }
    if (performance.now() - anchor.at > ANCHOR_TTL_MS) {
      this.anchor = null;
      return null;
    }
    const resized =
      Math.abs(anchor.box.right - anchor.box.left - box.width) > 0.5 ||
      Math.abs(anchor.box.bottom - anchor.box.top - box.height) > 0.5;
    if (!resized) {
      return null;
    }
    this.anchor = null;
    return anchor;
  }

  private anchored(anchor: Anchor, box: DOMRect): Point {
    return {
      x: anchor.right ? anchor.box.right - box.width : anchor.box.left,
      y: anchor.bottom ? anchor.box.bottom - box.height : anchor.box.top,
    };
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
