import { Loader, Popover } from "@mantine/core";
import { Pause, Play, RotateCcw, Volume2, VolumeX } from "lucide-react";
import { type MutableRefObject, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

function clock(seconds: number) {
  return (
    Math.floor(seconds / 60) +
    ":" +
    String(Math.floor(seconds % 60)).padStart(2, "0")
  );
}

export function DialogAudio({
  url,
  active,
}: {
  url: string;
  active: MutableRefObject<AbortController | null>;
}) {
  const { t } = useTranslation("inbox");
  const audio = useRef<HTMLAudioElement>(null);
  const slider = useRef<HTMLInputElement>(null);
  const request = useRef<AbortController | null>(null);
  const [status, setStatus] = useState<
    "idle" | "loading" | "playing" | "error"
  >("idle");
  const [duration, setDuration] = useState(0);
  const [position, setPosition] = useState(0);
  const [volume, setVolume] = useState(1);
  const [speed, setSpeed] = useState(1);

  useEffect(() => {
    const player = audio.current!;
    const bar = slider.current!;
    function wheel(event: WheelEvent) {
      // Scrolling through the chat should not seek through a recording.
      if (
        document.activeElement !== bar ||
        event.ctrlKey ||
        !event.deltaY ||
        bar.disabled
      )
        return;
      event.preventDefault();
      player.currentTime = Math.min(
        player.duration,
        Math.max(0, player.currentTime - Math.sign(event.deltaY) * 5),
      );
    }
    bar.addEventListener("wheel", wheel, { passive: false });
    return () => {
      bar.removeEventListener("wheel", wheel);
      if (active.current === request.current) active.current = null;
      request.current?.abort();
      if (player.src) URL.revokeObjectURL(player.src);
      player.removeAttribute("src");
      player.load();
    };
  }, [active]);

  async function toggle() {
    const player = audio.current!;
    if (status === "loading" || !player.paused) {
      request.current?.abort();
      return;
    }
    active.current?.abort();
    const controller = new AbortController();
    active.current = request.current = controller;
    const { signal } = controller;
    signal.addEventListener(
      "abort",
      () => {
        player.pause();
        setStatus("idle");
      },
      { once: true },
    );
    setStatus("loading");
    try {
      // Polling replaces the signed URL every few seconds. Keep one seekable
      // source for this message, even while paused. Only fetch on user demand.
      if (!player.src || player.error) {
        if (player.src) URL.revokeObjectURL(player.src);
        const response = await fetch(url, { signal });
        if (!response.ok) throw new Error("Audio unavailable");
        const blob = await response.blob();
        if (signal.aborted) return;
        player.src = URL.createObjectURL(blob);
      }
      player.playbackRate = speed;
      await player.play();
    } catch (error) {
      if (!signal.aborted) {
        // Some mobile browsers require another tap after an asynchronous load.
        setStatus(
          error instanceof DOMException && error.name === "NotAllowedError"
            ? "idle"
            : "error",
        );
      }
    }
  }

  const action =
    status === "playing"
      ? t("audioPause")
      : status === "loading"
        ? t("audioCancel")
        : status === "error"
          ? t("retry")
          : t("audioPlay");
  return (
    <div className="crm-audio" dir="ltr">
      <audio
        ref={audio}
        onDurationChange={({ currentTarget: el }) =>
          setDuration(Number.isFinite(el.duration) ? el.duration : 0)
        }
        onTimeUpdate={({ currentTarget: el }) => setPosition(el.currentTime)}
        onPlaying={() => setStatus("playing")}
        onPause={() => setStatus("idle")}
        onError={() => setStatus("error")}
      />
      <button
        type="button"
        className="crm-audio-play"
        title={action}
        aria-label={action}
        onClick={toggle}
      >
        {status === "loading" ? (
          <Loader size={16} color="white" />
        ) : status === "playing" ? (
          <Pause size={17} fill="currentColor" />
        ) : status === "error" ? (
          <RotateCcw size={17} />
        ) : (
          <Play size={17} fill="currentColor" />
        )}
      </button>
      <div>
        <input
          ref={slider}
          type="range"
          aria-label={t("audioSeek")}
          aria-valuetext={clock(position) + " / " + clock(duration)}
          title={t("audioSeekHint")}
          min={0}
          max={duration}
          step={0.1}
          value={position}
          disabled={!duration}
          onChange={(event) => {
            audio.current!.currentTime = event.target.valueAsNumber;
            setPosition(event.target.valueAsNumber);
          }}
        />
        <div className="crm-audio-info">
          <span>
            {clock(position)} / {duration ? clock(duration) : "–:––"}
          </span>
          <select
            aria-label={t("audioSpeed")}
            title={t("audioSpeed")}
            value={speed}
            onChange={(event) => {
              const rate = Number(event.target.value);
              audio.current!.playbackRate = rate;
              setSpeed(rate);
            }}
          >
            {[0.5, 0.75, 1, 1.25, 1.5, 1.75, 2].map((rate) => (
              <option key={rate} value={rate}>
                {rate}×
              </option>
            ))}
          </select>
          <Popover position="top" shadow="sm">
            <Popover.Target>
              <button
                type="button"
                aria-label={t("audioVolume")}
                title={t("audioVolume")}
              >
                {volume ? <Volume2 size={16} /> : <VolumeX size={16} />}
              </button>
            </Popover.Target>
            <Popover.Dropdown>
              <input
                aria-label={t("audioVolume")}
                type="range"
                min={0}
                max={1}
                step={0.05}
                value={volume}
                onChange={(event) => {
                  audio.current!.volume = event.target.valueAsNumber;
                  setVolume(event.target.valueAsNumber);
                }}
              />
            </Popover.Dropdown>
          </Popover>
        </div>
      </div>
      {status === "error" && (
        <span role="alert" className="crm-message-error">
          {t("audioError")}
        </span>
      )}
    </div>
  );
}
