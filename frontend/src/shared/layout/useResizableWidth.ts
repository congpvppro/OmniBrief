import {
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
  type RefObject,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";

export type ResizeDirection = "right" | "left";

export interface UseResizableWidthOptions {
  storageKey: string;
  defaultWidth: number;
  minWidth: number;
  maxWidth: number | (() => number);
  direction: ResizeDirection;
}

export interface UseResizableWidthResult {
  width: number;
  isDragging: boolean;
  clampedMin: number;
  clampedMax: number;
  resetWidth: () => void;
  handlePointerDown: (event: ReactPointerEvent<HTMLElement>) => void;
  handleKeyDown: (event: ReactKeyboardEvent<HTMLElement>) => void;
}

const KEYBOARD_STEP_PX = 16;

function resolveBound(bound: number | (() => number)): number {
  return typeof bound === "function" ? bound() : bound;
}

function clampWidth(value: number, minWidth: number, maxWidth: number): number {
  const safeMax = Math.max(minWidth, maxWidth);
  return Math.round(Math.min(safeMax, Math.max(minWidth, value)));
}

function readStoredWidth(storageKey: string): number | null {
  if (typeof window === "undefined") {
    return null;
  }
  try {
    const raw = window.localStorage.getItem(storageKey);
    if (!raw) {
      return null;
    }
    const parsed = Number(raw);
    return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
  } catch {
    return null;
  }
}

function persistWidth(storageKey: string, width: number): void {
  if (typeof window === "undefined") {
    return;
  }
  try {
    window.localStorage.setItem(storageKey, String(Math.round(width)));
  } catch {
    // Ignore storage quota or private-mode errors.
  }
}

function removeStoredWidth(storageKey: string): void {
  if (typeof window === "undefined") {
    return;
  }
  try {
    window.localStorage.removeItem(storageKey);
  } catch {
    // Ignore storage errors.
  }
}

/**
 * Tracks the horizontal width of a container element via ResizeObserver.
 */
export function useElementWidth(ref: RefObject<HTMLElement | null>, fallbackWidth = 1040): number {
  const [measuredWidth, setMeasuredWidth] = useState(fallbackWidth);

  useEffect(() => {
    const element = ref.current;
    if (!element) {
      return;
    }
    const updateWidth = () => {
      const next = element.getBoundingClientRect().width;
      if (next > 0) {
        setMeasuredWidth(next);
      }
    };
    updateWidth();

    if (typeof ResizeObserver === "undefined") {
      window.addEventListener("resize", updateWidth);
      return () => window.removeEventListener("resize", updateWidth);
    }

    const observer = new ResizeObserver((entries) => {
      for (const entry of entries) {
        if (entry.contentRect.width > 0) {
          setMeasuredWidth(entry.contentRect.width);
        }
      }
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, [ref]);

  return measuredWidth;
}

/**
 * Provides pointer-drag and keyboard resizing with clamped bounds and localStorage persistence.
 */
export function useResizableWidth({
  storageKey,
  defaultWidth,
  minWidth,
  maxWidth,
  direction,
}: UseResizableWidthOptions): UseResizableWidthResult {
  const maxWidthRef = useRef(maxWidth);
  maxWidthRef.current = maxWidth;

  const getBounds = useCallback(() => {
    const resolvedMax = resolveBound(maxWidthRef.current);
    const safeMax = Math.max(minWidth, resolvedMax);
    return { min: minWidth, max: safeMax };
  }, [minWidth]);

  const [rawWidth, setRawWidth] = useState<number>(() => {
    const stored = readStoredWidth(storageKey);
    const initialMax = Math.max(minWidth, resolveBound(maxWidth));
    return clampWidth(stored ?? defaultWidth, minWidth, initialMax);
  });
  const [isDragging, setIsDragging] = useState(false);

  const bounds = getBounds();
  const width = clampWidth(rawWidth, bounds.min, bounds.max);
  const widthRef = useRef(width);
  widthRef.current = width;

  useEffect(() => {
    const handleWindowResize = () => {
      const nextBounds = getBounds();
      setRawWidth((prev) => clampWidth(prev, nextBounds.min, nextBounds.max));
    };
    window.addEventListener("resize", handleWindowResize);
    return () => window.removeEventListener("resize", handleWindowResize);
  }, [getBounds]);

  const resetWidth = useCallback(() => {
    const nextBounds = getBounds();
    const resetValue = clampWidth(defaultWidth, nextBounds.min, nextBounds.max);
    setRawWidth(resetValue);
    removeStoredWidth(storageKey);
  }, [defaultWidth, getBounds, storageKey]);

  const handlePointerDown = useCallback(
    (event: ReactPointerEvent<HTMLElement>) => {
      if (event.button !== 0) {
        return;
      }
      event.preventDefault();
      const startX = event.clientX;
      const startWidth = widthRef.current;
      const sign = direction === "right" ? 1 : -1;
      const prevUserSelect = document.body.style.userSelect;
      const prevCursor = document.body.style.cursor;

      document.body.style.userSelect = "none";
      document.body.style.cursor = "col-resize";
      setIsDragging(true);

      let latestWidth = startWidth;

      const handlePointerMove = (moveEvent: PointerEvent) => {
        const delta = (moveEvent.clientX - startX) * sign;
        const currentBounds = getBounds();
        latestWidth = clampWidth(startWidth + delta, currentBounds.min, currentBounds.max);
        setRawWidth(latestWidth);
      };

      const finishDrag = () => {
        window.removeEventListener("pointermove", handlePointerMove);
        window.removeEventListener("pointerup", finishDrag);
        window.removeEventListener("pointercancel", finishDrag);
        document.body.style.userSelect = prevUserSelect;
        document.body.style.cursor = prevCursor;
        setIsDragging(false);
        persistWidth(storageKey, latestWidth);
      };

      window.addEventListener("pointermove", handlePointerMove);
      window.addEventListener("pointerup", finishDrag);
      window.addEventListener("pointercancel", finishDrag);
    },
    [direction, getBounds, storageKey],
  );

  const handleKeyDown = useCallback(
    (event: ReactKeyboardEvent<HTMLElement>) => {
      if (event.key === "Home") {
        event.preventDefault();
        resetWidth();
        return;
      }
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") {
        return;
      }
      event.preventDefault();
      const sign = direction === "right" ? 1 : -1;
      const delta = (event.key === "ArrowRight" ? 1 : -1) * sign * KEYBOARD_STEP_PX;
      const currentBounds = getBounds();
      const nextWidth = clampWidth(widthRef.current + delta, currentBounds.min, currentBounds.max);
      setRawWidth(nextWidth);
      persistWidth(storageKey, nextWidth);
    },
    [direction, getBounds, resetWidth, storageKey],
  );

  return {
    width,
    isDragging,
    clampedMin: bounds.min,
    clampedMax: bounds.max,
    resetWidth,
    handlePointerDown,
    handleKeyDown,
  };
}
