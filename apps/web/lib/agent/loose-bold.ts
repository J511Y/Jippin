/**
 * 한글 옆 굵은 글씨 보정 (react-markdown remark 플러그인).
 *
 * CommonMark 는 `**"따옴표"**라고`, `**(괄호)**를` 처럼 닫는 `**` 앞이 문장부호이고 뒤가
 * 글자이면 굵게로 읽지 않는다(플랭킹 규칙). 한국어는 조사가 바로 붙어 이 모양이 흔하고,
 * 그대로 두면 답변에 `**` 가 글자로 보인다. 파서가 굵게로 읽지 못해 글자로 남긴 `**…**`
 * 짝만 굵게로 바꾼다 — 이미 굵게로 읽힌 부분과 코드(`inlineCode`·`code`)는 글자 노드가
 * 아니라서 건드리지 않는다.
 */

type Node = {
  type: string;
  value?: string;
  children?: Node[];
};

// 한 줄 안에서, 안쪽이 공백으로 시작하거나 끝나지 않는 짝만. 별표를 품은 구간은 넘긴다.
const PAIR = /\*\*(?!\s)([^*\n]+?)(?<!\s)\*\*/g;

/** 글자 노드 하나를 [글자, 굵게, 글자…] 로 나눈다. 짝이 없으면 null. */
export function splitLooseBold(value: string): Node[] | null {
  const parts: Node[] = [];
  let at = 0;
  for (const match of value.matchAll(PAIR)) {
    const start = match.index;
    if (start > at) parts.push({ type: 'text', value: value.slice(at, start) });
    parts.push({ type: 'strong', children: [{ type: 'text', value: match[1] ?? '' }] });
    at = start + match[0].length;
  }
  if (parts.length === 0) return null;
  if (at < value.length) parts.push({ type: 'text', value: value.slice(at) });
  return parts;
}

function visit(node: Node) {
  if (!node.children) return;
  node.children = node.children.flatMap((child) => {
    if (child.type === 'text' && typeof child.value === 'string' && child.value.includes('**')) {
      return splitLooseBold(child.value) ?? [child];
    }
    visit(child);
    return [child];
  });
}

export function remarkLooseBold() {
  return (tree: Node) => visit(tree);
}
