// Optional client-local animation, never a publication or workspace mutation.
export const FRAMES = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"];
export const PERIOD = 100;
type Rect = { x: number; y: number; w: number; h: number };
const inside = (r: Rect, x: number, y: number) => x >= r.x && x < r.x + r.w && y >= r.y && y < r.y + r.h;
export const requested = (item: any) => item.spinner === true || (Array.isArray(item.badges) && item.badges.some((b: any) => b.spinner === true));

export function labels(item: any, frame: number): any {
  if (!requested(item)) return item;
  const out = { ...item }, glyph = FRAMES[frame % FRAMES.length];
  if (item.spinner === true) {
    const key = item.type === "message" ? "title" : "text";
    out[key] = `${glyph} ${item[key] ?? item.text ?? ""}`;
  }
  if (Array.isArray(item.badges)) out.badges = item.badges.map((b: any) => b.spinner === true && typeof b.text === "string" ? { ...b, text: `${glyph} ${b.text}` } : b);
  return out;
}

/** Records painted cells through clipping/overlays. Only a visible glyph arms a one-shot tick. */
export class Spinner {
  frame = 0;
  points: [number, number][] = [];
  private viewport: Rect = { x: 0, y: 0, w: 0, h: 0 };
  private timer: ReturnType<typeof setTimeout> | null = null;
  constructor(private redraw: () => void,
    private schedule: typeof setTimeout = setTimeout, private cancel: typeof clearTimeout = clearTimeout) {}
  get armed() { return this.timer !== null; }
  begin(w: number, h: number) { this.points = []; this.viewport = { x: 0, y: 0, w, h }; }
  cover(r: Rect) { this.points = this.points.filter(([x, y]) => !inside(r, x, y)); }
  finish() {
    if (!this.points.length) {
      if (this.timer !== null) this.cancel(this.timer);
      this.timer = null;
    } else if (this.timer === null) {
      this.timer = this.schedule(() => {
        this.timer = null;
        if (!this.points.length) return;
        this.frame = (this.frame + 1) % FRAMES.length;
        this.redraw(); // next paint decides whether another tick is needed
      }, PERIOD);
    }
  }
  /** All drawing clears covered cells; designated spinner rows additionally record their painted glyphs. */
  buffer<T extends { drawText: (...args: any[]) => any; fillRect: (...args: any[]) => any }>(buf: T, mark = false, clip = this.viewport): T {
    return {
      drawText: (s: string, x: number, y: number, ...args: any[]) => {
        this.cover({ x, y, w: Bun.stringWidth(s), h: 1 });
        const result = buf.drawText(s, x, y, ...args);
        if (mark) {
          let at = x;
          for (const ch of s) {
            if (ch === FRAMES[this.frame] && inside(clip, at, y) && inside(this.viewport, at, y)) this.points.push([at, y]);
            at += Bun.stringWidth(ch);
          }
        }
        return result;
      },
      fillRect: (x: number, y: number, w: number, h: number, ...args: any[]) => {
        this.cover({ x, y, w, h });
        return buf.fillRect(x, y, w, h, ...args);
      },
    } as T;
  }
}
