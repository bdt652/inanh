"use client";

import Image, { type ImageProps } from "next/image";
import { useState } from "react";

// Parent supplies a positioned, size-reserving image frame.
function ImageWithFeedback({ onLoad, onError, className = "", unoptimized, ...props }: ImageProps) {
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");
  const [attempt, setAttempt] = useState(0);

  return (
    <>
      {status === "loading" && (
        <span
          data-image-loading
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 bg-gradient-to-br from-[#f5e8d8] to-[#e8d3bc] motion-safe:animate-pulse"
        />
      )}
      <Image
        {...props}
        alt={props.alt}
        key={attempt}
        className={`${className} relative z-[1] ${status === "error" ? "opacity-0" : ""}`}
        unoptimized={attempt > 0 ? true : unoptimized}
        onLoad={(event) => {
          setStatus("ready");
          onLoad?.(event);
        }}
        onError={(event) => {
          setStatus("error");
          onError?.(event);
        }}
      />
      {status === "error" && (
        <span className="absolute inset-0 z-10 flex flex-col items-center justify-center gap-2 bg-[#f5e8d8] px-3 text-center text-sm text-[#59371d]">
          <span role="status">Chưa tải được ảnh</span>
          <button
            type="button"
            className="border border-current px-3 py-1 font-semibold focus-visible:outline-2 focus-visible:outline-offset-2"
            aria-label={`Thử tải lại ảnh: ${props.alt}`}
            onPointerDown={(event) => event.stopPropagation()}
            onClick={(event) => {
              event.stopPropagation();
              setStatus("loading");
              setAttempt((value) => value + 1);
            }}
          >
            Thử lại
          </button>
        </span>
      )}
    </>
  );
}

export default function FeedbackImage(props: ImageProps) {
  const sourceKey = typeof props.src === "string" ? props.src : "default" in props.src ? props.src.default.src : props.src.src;
  return <ImageWithFeedback key={sourceKey} {...props} />;
}
