import { useEffect, useRef, useState } from "react";
import { ActionIcon } from "@mantine/core";
import { Download, FileText, Paperclip, X } from "lucide-react";
import type { DialogImage } from "./ImageViewer";
import { taskLabel as t } from "./task-i18n";

export type TaskFile = DialogImage & { size: number; mime?: string };
export type DraftTaskFile = TaskFile & { local?: File };

const imageType = /^image\/(jpeg|png|gif|webp|avif|bmp)$/i;
const imageName = /\.(jpe?g|png|gif|webp|avif|bmp)$/i;

// Comment files include MIME. Task details return only the stored filename.
export function isImage(file: TaskFile) {
  return file.mime ? imageType.test(file.mime) : imageName.test(file.name);
}

export function pastedImages(data: DataTransfer) {
  const files = data.files.length
    ? Array.from(data.files)
    : Array.from(data.items, (item) => item.getAsFile());
  return files.flatMap((file) => {
    if (!file) return [];
    const ext = imageType.exec(file.type)?.[1].toLowerCase();
    if (!ext) return !file.type && imageName.test(file.name) ? [file] : [];
    // The upload endpoint infers content type from the file extension.
    const name = file.name.replace(/\.jpg$/i, ".jpeg").toLowerCase();
    if (name.length <= 200 && name.endsWith("." + ext)) return [file];
    return [new File([file], "image." + ext, { type: file.type })];
  });
}

function DraftThumbnail({ file }: { file: DraftTaskFile }) {
  const ref = useRef<HTMLImageElement>(null);
  useEffect(() => {
    if (!ref.current || !file.local) return;
    const url = URL.createObjectURL(file.local);
    ref.current.src = url;
    return () => URL.revokeObjectURL(url);
  }, [file.local]);
  return (
    <img ref={ref} alt={file.name} src={file.local ? undefined : file.url + "?preview=160"} />
  );
}

export function DraftAttachment({ file, busy, remove }: {
  file: DraftTaskFile;
  busy: boolean;
  remove: () => void;
}) {
  return (
    <div className="tc-draft-file task-draft-file">
      {isImage(file) ? <DraftThumbnail file={file} /> : <Paperclip size={16} />}
      <span title={file.name}>{file.name}</span>
      <ActionIcon type="button" color="gray" variant="subtle" disabled={busy}
        aria-label={t("removeFile") + " " + file.name} onClick={remove}>
        <X size={16} />
      </ActionIcon>
    </div>
  );
}

export function FileView({ file, open }: { file: TaskFile; open: () => void }) {
  const [failed, setFailed] = useState(false);
  return (
    <div className="tc-file">
      {isImage(file) && (
        <button type="button" className="tc-photo" onClick={open}>
          <img loading="lazy" src={file.url + (failed ? "" : "?preview=320")}
            alt={file.name} onError={() => setFailed(true)} />
        </button>
      )}
      <a href={file.url} download={file.name} title={t("download") + " · " + file.name}>
        {isImage(file) ? <Download size={15} /> : <FileText size={17} />}
        <span>{file.name}</span>
        <small>{Math.ceil(file.size / 1024)} КБ</small>
      </a>
    </div>
  );
}
