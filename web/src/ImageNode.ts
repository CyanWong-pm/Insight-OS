import { Node, mergeAttributes } from "@tiptap/core";

// Keep generated and server-sanitized images in the same authoritative document
// as text so editing, revision restore and export round-trip them together.
export const ImageNode = Node.create({
  name: "image",
  group: "block",
  atom: true,
  draggable: true,
  addAttributes() {
    return {
      src: { default: null },
      alt: { default: "" },
      title: { default: null },
      width: { default: null },
      height: { default: null },
    };
  },
  parseHTML() {
    return [
      {
        tag: "img[src]",
        getAttrs: (element) => {
          const src = element.getAttribute("src") || "";
          return /^\/api\/assets\/a_[a-f0-9]{64}\.png$/.test(src) ||
            /^https?:\/\//i.test(src)
            ? {}
            : false;
        },
      },
    ];
  },
  renderHTML({ HTMLAttributes }) {
    return ["img", mergeAttributes(HTMLAttributes)];
  },
});
