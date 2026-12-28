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

  it('답변 중에 보내려 해도 멈추지 않고, 초안을 둔 채 언제 보낼 수 있는지 알린다', () => {
    const stop = vi.fn();
    const send = vi.fn();
    const view = (busy: boolean, stopping = false) => (
      <MessageComposer busy={busy} stopping={stopping} onStop={stop} onSend={send} />
    );
    const { rerender } = render(view(true));
    const input = screen.getByLabelText('메시지 입력') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: '다음 질문' } });

    // 둥근 버튼은 답변 중에도 '보내기'다. 눌러도 답변을 멈추지 않는다.
    const sendButton = screen.getByRole('button', { name: '메시지 보내기' });
    expect(sendButton.hasAttribute('disabled')).toBe(false);
    expect(sendButton.getAttribute('aria-disabled')).toBe('true');
    fireEvent.click(sendButton);
    expect(stop).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
    expect(input.value).toBe('다음 질문');
    const notice = screen.getByRole('status');
    expect(notice.textContent).toBe('답변이 끝나면 보낼 수 있어요. 적은 내용은 그대로 남아 있어요.');

    // Enter 도 같은 안내로 답한다.
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(stop).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();

    // 답변이 끝나면 안내를 거두고 같은 버튼으로 보낸다.
    rerender(view(false));
    expect(screen.queryByRole('status')).toBeNull();
    expect(screen.queryByRole('button', { name: '답변 멈추기' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '메시지 보내기' }));
    expect(send).toHaveBeenCalledExactlyOnceWith('다음 질문');
    expect(stop).not.toHaveBeenCalled();
  });

  it('멈추기는 이름이 적힌 별도 버튼으로만 한다', () => {
    const stop = vi.fn();
    const send = vi.fn();
    const view = (stopping: boolean) => (
      <MessageComposer busy stopping={stopping} onStop={stop} onSend={send} />
    );
    const { rerender } = render(view(false));
    const stopButton = screen.getByRole('button', { name: '답변 멈추기' });
    expect(stopButton.textContent).toBe('답변 멈추기');
    fireEvent.click(stopButton);
    expect(stop).toHaveBeenCalledTimes(1);
    rerender(view(true));
    expect(screen.getByRole('button', { name: '멈추는 중' }).hasAttribute('disabled')).toBe(true);
    expect(send).not.toHaveBeenCalled();
  });

  it('빈 입력으로 답변 중에 보내기를 눌러도 안내나 오류를 띄우지 않는다', () => {
    render(<MessageComposer busy onStop={vi.fn()} onSend={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: '메시지 보내기' }));
    expect(screen.queryByRole('status')).toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('평면도 올리기 버튼은 길이 있을 때만 보이고 답변 중에는 잠근다', () => {
    const attach = vi.fn();
    const { rerender } = render(<MessageComposer onSend={vi.fn()} />);
    expect(screen.queryByRole('button', { name: '평면도 사진 올리기' })).toBeNull();
    rerender(<MessageComposer onSend={vi.fn()} onAttach={attach} />);
    fireEvent.click(screen.getByRole('button', { name: '평면도 사진 올리기' }));
    expect(attach).toHaveBeenCalledTimes(1);
    rerender(<MessageComposer onSend={vi.fn()} onAttach={attach} busy />);
    expect(screen.getByRole('button', { name: '평면도 사진 올리기' }).hasAttribute('disabled')).toBe(true);
  });

  it('검색 요청의 완료와 실제 주소 확인을 구분한다', () => {
    expect(toolStepText('search_address', 'succeeded')).toBe('주소 검색을 마쳤어요');
    expect(toolStepText('confirm_address', 'succeeded')).toBe('주소를 확인했어요');
  });
});
