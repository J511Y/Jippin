import { MantineProvider } from '@mantine/core';
import { renderToString } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { toolStepText } from '@/lib/agent/tool-labels';
import { jippinTheme } from '@/lib/mantine-theme';
import { cleanup, fireEvent, render, screen } from '@/test-utils';
import { MessageComposer } from './MessageComposer';

afterEach(cleanup);

describe('첫 질문과 주소 검색 복구', () => {
  it('서버 HTML만 보일 때 입력한 첫 질문을 지우거나 자동으로 보내지 않는다', () => {
    const send = vi.fn();
    const ui = <MessageComposer onSend={send} variant="compose" />;
    const container = document.createElement('div');
    document.body.appendChild(container);
    container.innerHTML = renderToString(<MantineProvider theme={jippinTheme}>{ui}</MantineProvider>);
    const question = '처음 입력한 질문이에요';
    container.querySelector('textarea')!.value = question;
    render(ui, { container, hydrate: true });
    expect((screen.getByLabelText('메시지 입력') as HTMLTextAreaElement).value).toBe(question);
    expect(send).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '메시지 보내기' }));
    expect(send).toHaveBeenCalledExactlyOnceWith(question);
  });

  it('검색 요청의 완료와 실제 주소 확인을 구분한다', () => {
    expect(toolStepText('search_address', 'succeeded')).toBe('주소 검색을 마쳤어요');
    expect(toolStepText('confirm_address', 'succeeded')).toBe('주소를 확인했어요');
  });
});
