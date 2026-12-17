import { cleanup, fireEvent, render, screen, waitFor } from '@/test-utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import userEvent from '@testing-library/user-event';

import { ChatActionsProvider } from '@/components/agent/chat-actions';

import { ConsultationForms } from './ConsultationForms';
import { maskedPhone } from './ConsultationReceipt';
import { QuickPrecheckConsultForm } from './QuickPrecheckConsultForm';

const mocks = vi.hoisted(() => ({
  lead: vi.fn(), session: vi.fn(), ensure: vi.fn(), track: vi.fn()
}));
vi.mock('@/lib/leads/api', () => ({ createLead: mocks.lead }));
vi.mock('@/lib/supabase/client', () => ({
  createClient: () => ({ auth: { getSession: mocks.session } })
}));
vi.mock('@/lib/leads/ensure-anonymous-session', () => ({ ensureAnonymousSession: mocks.ensure }));
vi.mock('@/lib/analytics/lead-cta', () => ({ trackLeadSubmit: mocks.track }));
vi.mock('@/lib/api/error', () => ({ parseApiError: (err: unknown) => err }));

beforeEach(() => {
  vi.resetAllMocks();
  // Mantine Textarea는 글꼴 로딩을 구독한다. jsdom에는 FontFaceSet이 없다.
  if (!document.fonts) Object.defineProperty(document, 'fonts', { value: new EventTarget(), configurable: true });
  mocks.session.mockResolvedValue({ data: { session: null } });
});
afterEach(cleanup);

function show(done = vi.fn(), preview = false) {
  return render(
    <ChatActionsProvider value={{ sessionId: 'test', busy: false, simulateUploads: preview, sendMessage: vi.fn() }}>
      <QuickPrecheckConsultForm
        prefillAddress="푸른아파트 101동 1203호" fromSession="test"
        expectedFloorplanAssetId="sheet" expectedSelectionKey="w|v#4567"
        context={{ verdict: '조건부 가능', targets: [
          { label: '비내력벽 후보', number: 1, kind: 'wall' },
          { label: '창호', number: 2, kind: 'window' }
        ] }} onSubmitted={done}
      />
    </ChatActionsProvider>
  );
}

const submit = () => screen.getByRole('button', { name: '상담 신청하기' });
const name = () => screen.getByRole('textbox', { name: /이름/ }) as HTMLInputElement;
const phone = () => screen.getByRole('textbox', { name: /연락처/ }) as HTMLInputElement;
function fill() {
  fireEvent.change(name(), { target: { value: '테스트' } });
  fireEvent.change(phone(), { target: { value: '01000001234' } });
}

describe('사전검토 상담 요청', () => {
  it('빈 칸에서도 누를 수 있고 잘못된 칸으로 돌아간다', async () => {
    const user = userEvent.setup();
    show();
    expect(submit().hasAttribute('disabled')).toBe(false);
    await user.click(submit());
    expect(document.activeElement).toBe(name());
    await user.type(name(), '테스트');
    await user.click(submit());
    expect(document.activeElement).toBe(phone());
    expect(mocks.lead).not.toHaveBeenCalled();
  });

  it('검토 내용은 요약으로 읽고 실제 접수는 한 번만 하며 완료 화면에는 가린 번호만 남긴다', async () => {
    const done = vi.fn();
    let finish!: () => void;
    mocks.lead.mockReturnValue(new Promise<void>((resolve) => { finish = resolve; }));
    const { container } = show(done);
    expect(screen.getByText('함께 전달돼요')).toBeTruthy();
    expect([...screen.getByRole('list', { name: '상담할 곳' }).children].map((li) =>
      li.textContent)).toEqual(['1비내력벽 후보', '2창호']);
    fill();
    expect(phone().value).toBe('010-0000-1234');
    const form = container.querySelector('form')!;
    fireEvent.submit(form);
    fireEvent.submit(form);
    await waitFor(() => expect(mocks.lead).toHaveBeenCalledTimes(1));
    expect(mocks.lead).toHaveBeenCalledWith({
      source_form: 'precheck_session', applicant_kind: 'individual',
      applicant_name: '테스트', applicant_phone: '010-0000-1234',
      road_addr_part1: '푸른아파트 101동 1203호', session_id: 'test',
      expected_floorplan_asset_id: 'sheet', expected_selection_key: 'w|v#4567',
      message: null
    });
    expect(screen.getByRole('button').hasAttribute('disabled')).toBe(true);
    finish();
    await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
    expect(done.mock.calls[0]?.[0].phone).toBe('010-****-1234');
    expect(JSON.stringify(done.mock.calls)).not.toContain('010-0000');
    expect(maskedPhone('02-000-1234')).toBe('02-***-1234');
    expect(mocks.track).toHaveBeenCalledTimes(1);
  });

  it.each([
    ['LEAD_FLOORPLAN_STALE', '도면이 바뀌어'],
    ['LEAD_SELECTION_STALE', '고른 곳이 바뀌어'],
    ['UNKNOWN', '접수 여부']
  ])('오류는 폼 안에서 확인하고 입력은 유지한다 %s', async (code, message) => {
    mocks.lead.mockRejectedValue({ code, message: '비공개 값' });
    const done = vi.fn();
    show(done);
    fill();
    fireEvent.click(submit());
    expect((await screen.findByRole('alert')).textContent).toContain(message);
    expect(phone().value).toBe('010-0000-1234');
    expect(name().value).toBe('테스트');
    expect(screen.queryByText(/비공개 값/)).toBeNull();
    expect(done).not.toHaveBeenCalled();
    expect(mocks.track).not.toHaveBeenCalled();
    expect(submit().hasAttribute('disabled')).toBe(false);
  });

  it('작성한 내용은 계정 조회로 덮지 않고 유효한 계정 연락처만 자동 입력한다', async () => {
    mocks.session.mockResolvedValueOnce({
      data: { session: { user: { user_metadata: { name: '계정' }, app_metadata: { phone: '01000001234' } } } }
    });
    show();
    fireEvent.change(name(), { target: { value: '직접 입력' } });
    await waitFor(() => expect(phone().readOnly).toBe(true));
    expect(phone().value).toBe('010-0000-1234');
    expect(name().value).toBe('직접 입력');
    expect(name().readOnly).toBe(false);
  });

  it('신청서가 여러 장이어도 제출 버튼은 한 곳만 열리고 각 초안이 유지된다', () => {
    render(
      <ConsultationForms>
        <QuickPrecheckConsultForm prefillAddress="첫 주소" />
        <QuickPrecheckConsultForm prefillAddress="둘째 주소" />
      </ConsultationForms>
    );
    expect(screen.getAllByText('상담 신청하기')).toHaveLength(1);
    fill();
    fireEvent.click(screen.getByText('이 신청서 열기'));
    expect(name().value).toBe('');
    expect(screen.getByText('첫 주소')).toBeTruthy();
    fireEvent.click(screen.getByText('이 신청서 열기'));
    expect(screen.getByText('둘째 주소')).toBeTruthy();
    expect(name().value).toBe('테스트');
    expect(mocks.lead).not.toHaveBeenCalled();
  });

  it('작성 중에 도면이 바뀌면 입력은 남기고 바뀐 내용을 확인한 뒤에만 접수한다', async () => {
    const view = (id: string) => (
      <QuickPrecheckConsultForm fromSession="test" expectedFloorplanAssetId={id} />
    );
    const { rerender } = render(view('first'));
    fireEvent.input(name(), { target: { value: '테스트' } });
    fireEvent.input(phone(), { target: { value: '01000001234' } });
    rerender(view('second'));
    fireEvent.click(submit());
    expect(mocks.lead).not.toHaveBeenCalled();
    const review = screen.getByText('새 내용으로 계속하기');
    expect(document.activeElement).toBe(review);
    fireEvent.click(review);
    expect(document.activeElement).toBe(submit());
    expect(phone().value).toBe('010-0000-1234');
    fireEvent.click(submit());
    await waitFor(() => expect(mocks.lead).toHaveBeenCalledWith(
      expect.objectContaining({ expected_floorplan_asset_id: 'second' })
    ));
  });

  it('미리보기에서는 사용자 조회와 실제 접수를 하지 않는다', () => {
    show(vi.fn(), true);
    fill();
    fireEvent.click(submit());
    expect(screen.getByRole('alert').textContent).toContain('미리보기');
    expect(mocks.session).not.toHaveBeenCalled();
    expect(mocks.ensure).not.toHaveBeenCalled();
    expect(mocks.lead).not.toHaveBeenCalled();
  });
});
