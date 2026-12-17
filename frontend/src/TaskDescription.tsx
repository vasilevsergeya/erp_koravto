import {
  createContext,
  Fragment,
  useContext,
  useEffect,
  useRef,
  type ReactNode,
} from "react";
import { Mark, Node, type Editor, type JSONContent } from "@tiptap/core";
import {
  EditorContent,
  NodeViewWrapper,
  ReactNodeViewRenderer,
  useEditor,
  useEditorState,
} from "@tiptap/react";
import { Color, TextStyle } from "@tiptap/extension-text-style";
import { Markdown } from "@tiptap/markdown";
import StarterKit from "@tiptap/starter-kit";
import {
  Bold,
  Italic,
  Underline,
  Strikethrough,
  List,
  ListOrdered,
  ImagePlus,
  Undo2,
  Redo2,
  RemoveFormatting,
} from "lucide-react";
import { NumberLinks } from "./CustomerNumber";
import {
  DraftThumbnail,
  FileView,
  isImage,
  pastedImages,
  type DraftTaskFile,
  type TaskFile,
} from "./TaskFiles";
import "./task-description.css";

export type DocumentTree = JSONContent;
const Files = createContext<DraftTaskFile[]>([]);
const Small = Mark.create({
  name: "small",
  parseHTML: () => [{ tag: "small" }],
  renderHTML: () => ["small", 0],
});

// No pasted URLs or embedded data. Resolve each picture against this task's file list.
const Picture = Node.create({
  name: "taskImage",
  group: "block",
  atom: true,
  draggable: true,
  addAttributes: () => ({ fileId: { default: null } }),
  renderHTML: () => ["div", { "data-task-picture": "" }],
  addNodeView() {
    return ReactNodeViewRenderer(function PictureView({ node }) {
      const file = useContext(Files).find((f) => f.id === node.attrs.fileId);
      return (
        <NodeViewWrapper className="task-picture" data-drag-handle>
          {file && <DraftThumbnail file={file} size={640} />}
        </NodeViewWrapper>
      );
    });
  },
});

export function resolvePictures(
  node: DocumentTree,
  ids: Map<string, string>,
): DocumentTree {
  if (node.type === "taskImage")
    return { type: node.type, attrs: { fileId: ids.get(node.attrs?.fileId) } };
  return node.content
    ? { ...node, content: node.content.map((n) => resolvePictures(n, ids)) }
    : node;
}

export function pictureIds(node?: DocumentTree | null): string[] {
  return node?.type === "taskImage"
    ? [node.attrs?.fileId]
    : (node?.content?.flatMap(pictureIds) ?? []);
}

type Props = {
  doc?: DocumentTree | null;
  text: string;
  files: DraftTaskFile[];
  disabled: boolean;
  onChange: (text: string, doc: DocumentTree) => void;
  add: (files: File[]) => DraftTaskFile[];
};

function Toolbar({
  editor,
  insert,
}: {
  editor: Editor;
  insert: (files: File[]) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const state = useEditorState({
    editor,
    selector: ({ editor: e }) => ({
      heading: e.getAttributes("heading").level,
      small: e.isActive("small"),
      color: e.getAttributes("textStyle").color,
      bold: e.isActive("bold"),
      italic: e.isActive("italic"),
      underline: e.isActive("underline"),
      strike: e.isActive("strike"),
      bullet: e.isActive("bulletList"),
      ordered: e.isActive("orderedList"),
    }),
  });
  const chain = () => editor.chain().focus();
  function button(
    label: string,
    icon: ReactNode,
    run: () => void,
    active?: boolean,
  ) {
    return (
      <button
        type="button"
        aria-label={label}
        title={label}
        aria-pressed={active}
        onMouseDown={(e) => e.preventDefault()}
        onClick={run}
      >
        {icon}
      </button>
    );
  }
  return (
    <div
      className="task-format"
      role="toolbar"
      aria-label="Форматирование описания"
    >
      <select
        aria-label="Стиль текста"
        value={state.small ? "small" : state.heading || "p"}
        onChange={(e) => {
          const format = e.target.value;
          const c = chain().unsetMark("small");
          if (format === "small") c.setParagraph().setMark("small").run();
          else if (format === "p") c.setParagraph().run();
          else
            c.setHeading({
              level: Number(format) as 1 | 2 | 3 | 4 | 5 | 6,
            }).run();
        }}
      >
        <option value="p">Normal text</option>
        <option value="small">Small Text</option>
        {[1, 2, 3, 4, 5, 6].map((n) => (
          <option key={n} value={n}>
            Heading {n}
          </option>
        ))}
      </select>
      {button("Жирный", <Bold />, () => chain().toggleBold().run(), state.bold)}
      {button(
        "Курсив",
        <Italic />,
        () => chain().toggleItalic().run(),
        state.italic,
      )}
      {button(
        "Подчёркнутый",
        <Underline />,
        () => chain().toggleUnderline().run(),
        state.underline,
      )}
      {button(
        "Зачёркнутый",
        <Strikethrough />,
        () => chain().toggleStrike().run(),
        state.strike,
      )}
      <input
        type="color"
        title="Цвет текста"
        aria-label="Цвет текста"
        value={/^#[0-9a-f]{6}$/i.test(state.color) ? state.color : "#203932"}
        onChange={(e) => chain().setColor(e.target.value).run()}
      />
      {button("Очистить форматирование", <RemoveFormatting />, () =>
        chain().unsetAllMarks().clearNodes().run(),
      )}
      {button(
        "Маркированный список",
        <List />,
        () => chain().toggleBulletList().run(),
        state.bullet,
      )}
      {button(
        "Нумерованный список",
        <ListOrdered />,
        () => chain().toggleOrderedList().run(),
        state.ordered,
      )}
      {button("Вставить изображение", <ImagePlus />, () =>
        input.current?.click(),
      )}
      <input
        type="file"
        ref={input}
        hidden
        multiple
        accept="image/png,image/jpeg,image/gif,image/webp,image/avif,image/bmp"
        onChange={(e) => {
          insert(Array.from(e.target.files || []));
          e.target.value = "";
        }}
      />
      {button("Отменить ввод", <Undo2 />, () => chain().undo().run())}
      {button("Повторить ввод", <Redo2 />, () => chain().redo().run())}
    </div>
  );
}

export function TaskDescriptionEditor({
  doc,
  text,
  files,
  onChange,
  add,
  disabled,
}: Props) {
  const addRef = useRef(add);
  addRef.current = add;
  function insert(input: File[], pos?: number) {
    const pictures = addRef
      .current(input)
      .filter(isImage)
      .map((file) => ({ type: "taskImage", attrs: { fileId: file.id } }));
    if (pictures.length && editor) {
      const chain = editor.chain().focus();
      if (pos != null) chain.setTextSelection(pos);
      chain.insertContent(pictures).run();
      // A selected image would be replaced by the next paste. Move into the
      // paragraph immediately after the last inserted picture.
      const last = pictures[pictures.length - 1].attrs.fileId;
      let after = -1;
      editor.state.doc.descendants((node, at) => {
        if (node.type.name === "taskImage" && node.attrs.fileId === last)
          after = at + node.nodeSize;
      });
      if (after >= 0) {
        if (!editor.state.doc.nodeAt(after)?.isTextblock)
          editor.commands.insertContentAt(after, { type: "paragraph" });
        editor.commands.setTextSelection(after + 1);
      }
    }
  }
  const editor = useEditor({
    extensions: [
      StarterKit.configure({
        link: { openOnClick: false },
        trailingNode: { node: "paragraph" },
      }),
      Markdown.configure({ markedOptions: { breaks: true } }),
      TextStyle,
      Color,
      Small,
      Picture,
    ],
    content: doc || text,
    contentType: doc ? "json" : "markdown",
    editorProps: {
      attributes: {
        role: "textbox",
        "aria-label": "Описание",
        "aria-multiline": "true",
        dir: "auto",
      },
      handlePaste(_view, event) {
        if (!event.clipboardData?.files.length) return false;
        const pics = pastedImages(event.clipboardData);
        insert(
          pics.length === event.clipboardData.files.length
            ? pics
            : Array.from(event.clipboardData.files),
        );
        return true;
      },
      handleDrop(view, event) {
        if (!event.dataTransfer?.files.length) return false;
        const pos = view.posAtCoords({
          left: event.clientX,
          top: event.clientY,
        })?.pos;
        insert(Array.from(event.dataTransfer.files), pos);
        return true;
      },
    },
    onUpdate({ editor: e }) {
      onChange(e.getText({ blockSeparator: "\n" }).trim(), e.getJSON());
    },
  });
  useEffect(() => {
    if (!editor) return;
    editor.setEditable(!disabled, false);
    const { tr } = editor.state;
    editor.state.doc.descendants((node, pos) => {
      if (
        node.type.name === "taskImage" &&
        !files.some((f) => f.id === node.attrs.fileId)
      ) {
        const start = tr.mapping.map(pos);
        tr.delete(start, start + node.nodeSize);
      }
    });
    if (tr.docChanged) editor.view.dispatch(tr.setMeta("addToHistory", false));
  }, [editor, files, disabled, doc]);
  return (
    <div>
      <div className="task-editor-label">Описание</div>
      <fieldset className="task-editor" disabled={disabled}>
        {editor && <Toolbar editor={editor} insert={insert} />}
        <Files.Provider value={files}>
          <EditorContent editor={editor} className="task-rich" />
        </Files.Provider>
      </fieldset>
      <small className="muted">
        Вставьте картинку в текст через Ctrl+V или ⌘V либо перетащите её сюда.
      </small>
    </div>
  );
}

// Render only supported nodes, never HTML supplied by the user.
export function TaskDocument({
  doc,
  files,
  open,
}: {
  doc: DocumentTree;
  files: TaskFile[];
  open: (file: TaskFile) => void;
}) {
  function render(node: DocumentTree): ReactNode {
    const content = node.content?.map((child, i) => (
      <Fragment key={i}>{render(child)}</Fragment>
    ));
    switch (node.type) {
      case "text": {
        let value: ReactNode = node.marks?.some((m) => m.type === "link") ? (
          node.text
        ) : (
          <NumberLinks text={node.text || ""} />
        );
        for (const mark of node.marks ?? []) {
          const attrs = mark.attrs;
          switch (mark.type) {
            case "bold":
              value = <strong>{value}</strong>;
              break;
            case "italic":
              value = <em>{value}</em>;
              break;
            case "underline":
              value = <u>{value}</u>;
              break;
            case "strike":
              value = <s>{value}</s>;
              break;
            case "code":
              value = <code>{value}</code>;
              break;
            case "small":
              value = <small>{value}</small>;
              break;
            case "textStyle":
              value = <span style={{ color: attrs?.color }}>{value}</span>;
              break;
            case "link":
              if (/^(https?:\/\/|mailto:|\/\?client=)/i.test(attrs?.href))
                value = (
                  <a href={attrs?.href} rel="noreferrer">
                    {value}
                  </a>
                );
          }
        }
        return value;
      }
      case "taskImage": {
        const file = files.find(
          (f) => f.id === node.attrs?.fileId && isImage(f),
        );
        return (
          file && (
            <div className="tc-files task-inline">
              <FileView file={file} open={() => open(file)} />
            </div>
          )
        );
      }
      case "heading": {
        const Heading =
          (["h1", "h2", "h3", "h4", "h5", "h6"] as const)[
            node.attrs?.level - 1
          ] || "h2";
        return <Heading>{content}</Heading>;
      }
      case "paragraph":
        return <p>{content || <br />}</p>;
      case "hardBreak":
        return <br />;
      case "horizontalRule":
        return <hr />;
      case "bulletList":
        return <ul>{content}</ul>;
      case "orderedList":
        return <ol start={node.attrs?.start}>{content}</ol>;
      case "listItem":
        return <li>{content}</li>;
      case "blockquote":
        return <blockquote>{content}</blockquote>;
      case "codeBlock":
        return (
          <pre>
            <code>{content}</code>
          </pre>
        );
      default:
        return content;
    }
  }
  return <div className="task-rich">{render(doc)}</div>;
}
