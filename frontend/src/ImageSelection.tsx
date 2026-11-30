import { useState, type CSSProperties, type PointerEvent } from "react";

export type ImageRegion = {
  x: number;
  y: number;
  width: number;
  height: number;
};
type Point = { x: number; y: number };

function rectangle(start: Point, end: Point): ImageRegion {
  return {
    x: Math.min(start.x, end.x),
    y: Math.min(start.y, end.y),
    width: Math.abs(end.x - start.x),
    height: Math.abs(end.y - start.y),
  };
}

export function ImageSelection({
  size,
  angle,
  scale,
  selecting,
  region,
  onSelect,
}: {
  size: { w: number; h: number };
  angle: number;
  scale: number;
  selecting: boolean;
  region: ImageRegion | null;
  onSelect: (value: ImageRegion) => void;
}) {
  const [drag, setDrag] = useState<{
    id: number;
    start: Point;
    end: Point;
  } | null>(null);

  function imagePoint(event: PointerEvent<HTMLDivElement>): Point {
    const bounds = event.currentTarget.getBoundingClientRect();
    const u = Math.max(
      0,
      Math.min(1, (event.clientX - bounds.left) / bounds.width),
    );
    const v = Math.max(
      0,
      Math.min(1, (event.clientY - bounds.top) / bounds.height),
    );
    let x = u,
      y = v;
    if (angle === 90) [x, y] = [v, 1 - u];
    if (angle === 180) [x, y] = [1 - u, 1 - v];
    if (angle === 270) [x, y] = [1 - v, u];
    return { x: Math.round(x * size.w), y: Math.round(y * size.h) };
  }

  const shown = drag ? rectangle(drag.start, drag.end) : region;
  const overlay: CSSProperties = {
    width: size.w * scale,
    height: size.h * scale,
    transform: `translate(-50%, -50%) rotate(${angle}deg)`,
  };
  return (
    <div
      aria-hidden="true"
      className={`gallery-selection-layer${selecting ? " selecting" : ""}`}
      style={overlay}
      onPointerDown={(event) => {
        if (
          !event.isPrimary ||
          event.button !== 0 ||
          (event.pointerType === "touch" && !selecting)
        )
          return;
        const start = imagePoint(event);
        event.currentTarget.setPointerCapture(event.pointerId);
        setDrag({ id: event.pointerId, start, end: start });
      }}
      onPointerMove={(event) => {
        if (drag?.id === event.pointerId)
          setDrag({ ...drag, end: imagePoint(event) });
      }}
      onPointerUp={(event) => {
        if (drag?.id !== event.pointerId) return;
        const next = rectangle(drag.start, imagePoint(event));
        setDrag(null);
        if (next.width * scale >= 4 && next.height * scale >= 4) onSelect(next);
      }}
      onLostPointerCapture={() => setDrag(null)}
      onPointerCancel={() => setDrag(null)}
    >
      {shown && (
        <div
          className="gallery-selected-region"
          style={{
            left: `${(100 * shown.x) / size.w}%`,
            top: `${(100 * shown.y) / size.h}%`,
            width: `${(100 * shown.width) / size.w}%`,
            height: `${(100 * shown.height) / size.h}%`,
          }}
        />
      )}
    </div>
  );
}
