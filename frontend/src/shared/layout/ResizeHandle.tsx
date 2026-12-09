import type { KeyboardEventHandler, PointerEventHandler } from "react";

interface ResizeHandleProps {
  label: string;
  value: number;
  min: number;
  max: number;
  isDragging: boolean;
  onPointerDown: PointerEventHandler<HTMLDivElement>;
  onKeyDown: KeyboardEventHandler<HTMLDivElement>;
  onReset: () => void;
  testId?: string;
  className?: string;
}

/**
 * Accessible vertical separator handle for resizing adjacent workspace panes.
 */
export function ResizeHandle({
  label,
  value,
  min,
  max,
  isDragging,
  onPointerDown,
  onKeyDown,
  onReset,
  testId,
  className = "hidden lg:flex",
}: ResizeHandleProps) {
  return (
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label={label}
      aria-valuenow={Math.round(value)}
      aria-valuemin={Math.round(min)}
      aria-valuemax={Math.round(max)}
      tabIndex={0}
      data-testid={testId}
      data-dragging={isDragging ? "true" : "false"}
      title={`${label} (drag or use ←/→ arrows, double-click to reset)`}
      onPointerDown={onPointerDown}
      onKeyDown={onKeyDown}
      onDoubleClick={onReset}
      className={`ob-resize-handle ${className}`.trim()}
    />
  );
}
