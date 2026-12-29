/**
 * remark 外掛：檔名有空白又沒有用 <> 包住的圖片，Markdown 不當成圖片、整串變成文字；把它補成圖片（ADR-0386）。
 * 有協定的不碰；補出來的和其他圖片一樣要過 `decideMarkdownImage`。
 */
import { PICTURE_SUFFIX } from "@/lib/projectPictures";

interface Node { type: string; value?: string; alt?: string; url?: string; children?: Node[] }

/** 兩個括號各是說明與路徑：路徑裡至少一個空白、以圖片副檔名結尾。 */
const SPACED = new RegExp(String.raw`!\[([^[\]\n]*)\]\(([^ :<>"[\]\n]* [^:<>"[\]\n]*?${PICTURE_SUFFIX})\)`, "i");

function mend(node: Node): Node[] {
  if (node.children) node.children = node.children.flatMap(mend);
  if (node.type !== "text" || !node.value) return [node];
  return node.value.split(SPACED).flatMap((part, i, all): Node[] => {
    if (i % 3 === 1) return [{ type: "image", alt: part, url: all[i + 1] }];
    return i % 3 === 0 && part ? [{ type: "text", value: part }] : [];
  });
}

export const spacedPictures = () => (tree: Node) => { mend(tree); };
