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

  it('빈 메시지 전송은 입력창으로 안내하고 적으면 오류가 사라진다', () => {
    const send = vi.fn();
    render(<MessageComposer onSend={send} />);
    const input = screen.getByLabelText('메시지 입력');
    const button = screen.getByRole('button', { name: '메시지 보내기' });
    expect(button.hasAttribute('disabled')).toBe(false);
    fireEvent.click(button);
    expect(document.activeElement).toBe(input);
    expect(input.getAttribute('aria-invalid')).toBe('true');
    expect(input.getAttribute('aria-describedby')).toContain(screen.getByRole('alert').id);
    fireEvent.input(input, { target: { value: '질문' } });
    expect(screen.queryByRole('alert')).toBeNull();
    expect(send).not.toHaveBeenCalled();
  });

  it('답변 중에는 다음 질문을 보존하고 명시적으로 중지한 뒤 새 질문을 보낸다', () => {
    const stop = vi.fn();
    const send = vi.fn();
    const view = (busy: boolean, stopping = false) => (
      <MessageComposer busy={busy} stopping={stopping} onStop={stop} onSend={send} />
    );
    const { rerender } = render(view(true));
    const input = screen.getByLabelText('메시지 입력') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: '다음 질문' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(send).not.toHaveBeenCalled();
    expect(stop).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '답변 멈추기' }));
    rerender(view(true, true));
    expect(screen.getByRole('button', { name: '멈추는 중' }).hasAttribute('disabled')).toBe(true);
    rerender(view(false));
    expect(input.value).toBe('다음 질문');
    // 멈추려던 클릭이 방금 바뀐 '보내기' 버튼에 떨어져도 초안을 보내지 않는다.
    fireEvent.click(screen.getByRole('button', { name: '메시지 보내기' }));
    expect(send).not.toHaveBeenCalled();
    const later = Date.now() + 1000;
    vi.spyOn(Date, 'now').mockReturnValue(later);
    fireEvent.click(screen.getByRole('button', { name: '메시지 보내기' }));
    vi.restoreAllMocks();
    expect(send).toHaveBeenCalledExactlyOnceWith('다음 질문');
    expect(stop).toHaveBeenCalledTimes(1);
  });

  it('검색 요청의 완료와 실제 주소 확인을 구분한다', () => {
    expect(toolStepText('search_address', 'succeeded')).toBe('주소 검색을 마쳤어요');
    expect(toolStepText('confirm_address', 'succeeded')).toBe('주소를 확인했어요');
  });
});
