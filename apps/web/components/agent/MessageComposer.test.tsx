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

    // 적은 글이 있으면 둥근 버튼은 답변 중에도 '보내기'다. 눌러도 답변을 멈추지 않는다.
    const sendButton = screen.getByRole('button', { name: '메시지 보내기' });
    expect(sendButton.hasAttribute('disabled')).toBe(false);
    expect(sendButton.getAttribute('aria-disabled')).toBe('true');
    // 안내는 보내 보기 전에도 떠 있고, 멈추기는 그 옆에 있다.
    expect(screen.getByRole('status').textContent).toBe('답변이 끝나면 보낼 수 있어요.');
    fireEvent.click(sendButton);
    expect(stop).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
    expect(input.value).toBe('다음 질문');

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

  it('답변 중이고 적은 글이 없으면 보내기 자리의 버튼이 멈추기가 된다', () => {
    const stop = vi.fn();
    const send = vi.fn();
    const view = (stopping: boolean) => (
      <MessageComposer busy stopping={stopping} onStop={stop} onSend={send} />
    );
    const { rerender, container } = render(view(false));
    // 보내기 버튼은 없고, 같은 자리(입력창 안)의 버튼 하나가 멈추기다.
    expect(screen.queryByRole('button', { name: '메시지 보내기' })).toBeNull();
    const stopButton = screen.getByRole('button', { name: '답변 멈추기' });
    expect(container.querySelector('.chat-composer')?.contains(stopButton)).toBe(true);
    expect(screen.queryByRole('status')).toBeNull();
    fireEvent.click(stopButton);
    expect(stop).toHaveBeenCalledTimes(1);
    // 빈 입력의 Enter 는 멈추지 않는다.
    fireEvent.keyDown(screen.getByLabelText('메시지 입력'), { key: 'Enter' });
    expect(stop).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('alert')).toBeNull();
    rerender(view(true));
    expect(screen.getByRole('button', { name: '멈추는 중' }).hasAttribute('disabled')).toBe(true);
    expect(send).not.toHaveBeenCalled();
  });

  it('글을 적어 둔 동안에는 안내 옆의 버튼으로 멈춘다', () => {
    const stop = vi.fn();
    render(<MessageComposer busy onStop={stop} onSend={vi.fn()} />);
    fireEvent.change(screen.getByLabelText('메시지 입력'), { target: { value: '다음 질문' } });
    const stopButton = screen.getByRole('button', { name: '답변 멈추기' });
    expect(stopButton.textContent).toBe('답변 멈추기');
    fireEvent.click(stopButton);
    expect(stop).toHaveBeenCalledTimes(1);
    expect((screen.getByLabelText('메시지 입력') as HTMLTextAreaElement).value).toBe('다음 질문');
    // 글을 지우면 안내가 사라지고 멈추기는 다시 보내기 자리로 간다.
    fireEvent.change(screen.getByLabelText('메시지 입력'), { target: { value: '' } });
    expect(screen.queryByRole('status')).toBeNull();
    expect(screen.getAllByRole('button', { name: '답변 멈추기' })).toHaveLength(1);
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
