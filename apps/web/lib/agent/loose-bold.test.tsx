import { describe, expect, it } from 'vitest';

import { ChatMarkdown } from '@/components/agent/ChatMarkdown';
import { render } from '@/test-utils';

import { splitLooseBold } from './loose-bold';

function html(content: string) {
  const { container } = render(<ChatMarkdown content={content} />);
  return container.querySelector('.chat-markdown')!;
}

describe('splitLooseBold', () => {
  it('글자로 남은 굵게 짝을 나눈다', () => {
    expect(splitLooseBold('벽은 **"비내력벽"**이라고 해요')).toEqual([
      { type: 'text', value: '벽은 ' },
      { type: 'strong', children: [{ type: 'text', value: '"비내력벽"' }] },
      { type: 'text', value: '이라고 해요' }
    ]);
  });

  it('짝이 없거나 안쪽이 공백으로 시작·끝나면 그대로 둔다', () => {
    expect(splitLooseBold('별표 ** 하나')).toBeNull();
    expect(splitLooseBold('2 ** 3 ** 4')).toBeNull();
    expect(splitLooseBold('**열기만')).toBeNull();
  });
});

describe('ChatMarkdown 굵은 글씨', () => {
  it.each([
    ['**"행위허가"**라고 불러요', '"행위허가"'],
    ['이 벽은 **(비내력벽)**이에요', '(비내력벽)'],
    ['먼저 **\u201C준공도면\u201D**을 확인해요', '\u201C준공도면\u201D'],
    ['결과는 **「조건부 가능」**입니다', '「조건부 가능」'],
    ['**철거 가능(조건부)**으로 보여요', '철거 가능(조건부)']
  ])('%s', (content, bold) => {
    const root = html(content);
    expect(root.textContent).not.toContain('**');
    expect(root.querySelector('strong')?.textContent).toBe(bold);
  });

  it('한 문단의 여러 곳을 모두 굵게 바꾼다', () => {
    const root = html('**"가"**와 **"나"**를 봐요');
    expect([...root.querySelectorAll('strong')].map((node) => node.textContent)).toEqual(['"가"', '"나"']);
    expect(root.textContent).toBe('"가"와 "나"를 봐요');
  });

  it('원래 굵게로 읽히는 글은 그대로다', () => {
    const root = html('**철거**는 어려워요. 목록:\n\n- **벽** 하나');
    expect([...root.querySelectorAll('strong')].map((node) => node.textContent)).toEqual(['철거', '벽']);
    expect(root.textContent).not.toContain('**');
  });

  it('코드 안의 별표는 건드리지 않는다', () => {
    const root = html('`**"그대로"**라고` 적어요');
    expect(root.querySelector('strong')).toBeNull();
    expect(root.querySelector('code')?.textContent).toBe('**"그대로"**라고');
  });

  it('짝이 맞지 않는 별표는 글자로 둔다', () => {
    const root = html('면적은 3 ** 2 로 계산해요');
    expect(root.querySelector('strong')).toBeNull();
    expect(root.textContent).toContain('**');
  });
});
