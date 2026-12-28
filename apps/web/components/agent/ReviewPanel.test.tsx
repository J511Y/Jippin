import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@/test-utils';
import type { ReviewForm, SessionResponse } from '@/lib/sessions/api';
import { ChatActionsProvider } from './chat-actions';
import { ReviewPanel } from './ReviewPanel';

const resolveAnswer = vi.hoisted(() => vi.fn());
vi.mock('@/lib/sessions/api', async (original) => ({ ...await original<object>(), resolveReviewAnswer: resolveAnswer }));
const send = vi.fn();
const session = {
  selected_floorplan_asset_id: 'file', work_detail_revision: 'place', has_report: false,
  address: { road_address:'가상로 10', building_dong:'101', unit_ho:'1203' },
  register_state: { status:'completed', verified:true, unit_floor:'12', dong_households:135 }
};
const inner = { boundary:'inner' };
const form: Extract<ReviewForm, {status:'questions'}> = {
  status:'questions', revision:'where', floor:12, extrinsic_window:false, history:[],
  questions:[
    { key:'boundary', label:'창호', title:'어느 창인가요?', when:{},
      options:[{value:'inner',label:'실내와 발코니 사이'},{value:'outer',label:'바깥 창'}] },
    { key:'sprinkler',label:'스프링클러',title:'물이 닿나요?',when:inner,
      options:[{value:'yes',label:'전체에 닿아요'},{value:'no',label:'아니요'}] },
    { key:'window',label:'바깥 창',title:'어떤 창인가요?',when:{...inner,sprinkler:'no',floor_min:'3'},
      options:[{value:'fixed',label:'고정창'}] },
    { key:'stairs',label:'계단실',title:'계단실은 몇 곳인가요?',when:{...inner,floor_min:'4'},
      options:[{value:'multiple',label:'두 곳 이상'},{value:'one',label:'한 곳'}] },
    { key:'escape',label:'대피공간·경량칸막이',title:'대피공간이 있나요?',
      when:{...inner,stairs:'one',floor_min:'4'},options:[{value:'yes',label:'있어요'}] }
  ]
};

function panel(review: ReviewForm | null, changes: Record<string, unknown> = {}, announce = false) {
  return (
    <ChatActionsProvider value={{
      sessionId:'session', busy:false, sendMessage:send,
      session:{ ...session, review_form: review, ...changes } as SessionResponse
    }}>
      <ReviewPanel announce={announce} />
    </ChatActionsProvider>
  );
}

afterEach(() => { cleanup(); vi.resetAllMocks(); });
function choose(name: string) {
  const option = screen.queryByRole('radio', { name });
  if (option) fireEvent.click(option);
  fireEvent.click(screen.getByRole('button', { name: option ? '다음' : name }));
}
const noReport = () => expect(screen.queryByText('리포트 만들기')).toBeNull();

describe('대장 확인과 선택 부위 검토', () => {
  it('서버가 허용한 미확인 답만 조건부 검토에 제출한다', async () => {
    resolveAnswer.mockResolvedValue(null);
    render(panel({ ...form, questions: form.questions.map(q => ({ ...q, allow_unconfirmed: q.key !== 'boundary' })) }));
    choose('실내와 발코니 사이');
    expect(screen.queryByText('건너뛰기')).toBeNull();
    choose('잘 모르겠어요');
    fireEvent.click(screen.getByRole('radio', { name: '직접 적을게요' }));
    fireEvent.change(screen.getByRole('textbox'), { target: { value: '확인이 필요해요' } });
    choose('다음');
    await screen.findByRole('button',{name:'리포트 만들기'});
    choose('리포트 만들기');
    expect(send).toHaveBeenCalledWith(expect.stringContaining('스프링클러 잘 모르겠어요'), expect.any(Function),
      { review: { revision: 'where', answers: { boundary: 'inner', sprinkler: '_unsure', stairs: 'note:확인이 필요해요' } } });
  });

  it('직접 적은 창호 위치를 다시 고르지 않고 판정에 반영한다', async () => {
    resolveAnswer.mockResolvedValue('inner');
    render(panel({ ...form, questions: [{ ...form.questions[0]!, allow_unconfirmed: false }] }));
    fireEvent.click(screen.getByRole('radio', { name: '직접 적을게요' }));
    fireEvent.change(screen.getByRole('textbox'), {target:{value:'둘 다 실내와 발코니 사이'}});
    choose('다음');
    fireEvent.click(await screen.findByRole('button',{name:'리포트 만들기'}));
    expect(send).toHaveBeenCalledWith(expect.stringContaining('직접 입력: 둘 다 실내와 발코니 사이'),expect.any(Function),
      {review:{revision:'where',answers:{boundary:'inner'},written:{boundary:'둘 다 실내와 발코니 사이'}}});
  });

  it('확인하지 못한 설비는 한 번에 검토 사항으로 넘긴다', () => {
    render(panel({...form, drawing_boundary:'BALCONY_BOUNDARY', questions:[
      {...form.questions[1]!,when:{},allow_unconfirmed:true},
      {...form.questions[3]!,when:{floor_min:'4'},allow_unconfirmed:true}
    ]}));
    choose('현재 정보로 리포트 만들기');
    expect(send).toHaveBeenCalledWith(expect.stringContaining('스프링클러 건너뜀 · 계단실 건너뜀'),expect.any(Function),
      {review:{revision:'where',answers:{sprinkler:'_skip',stairs:'_skip'}}});
  });

  it('도면에서 외부 창을 확인하면 질문 없이 리포트를 요청한다', () => {
    render(panel({...form, questions:[], drawing_boundary:'EXTERIOR',extrinsic_window:true}));
    expect(screen.queryByRole('radiogroup')).toBeNull();
    choose('리포트 만들기');
    expect(send).toHaveBeenCalledWith('이 내용으로 리포트를 만들어 주세요.', expect.any(Function), {review:{revision:'where',answers:{}}});
  });

  it.each([true, false])('첨부와 세대가 확인되면 도면을 다시 받지 않고 대장만 다시 요청한다 (동 구분 없음 %s)', (single) => {
    const address = single
      ? { road_address: '가상로 10', unit_ho: '1203호', building_identity: { dong_absent: true } }
      : session.address;
    const info = { id: 'session', work_enabled: true, register_state: {status:'failed'}, address };
    const view = render(panel(null, info));
    expect(screen.queryByLabelText('동')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '대장만 다시 확인' }));
    expect(send).toHaveBeenCalledOnce();
    expect(send).toHaveBeenCalledWith(
      (single ? '동 구분이 없어요.' : '101동') + ' 1203호예요. 건축물대장도 확인해 주세요.',
      undefined, { address_revision: 'place', unit_ho: '1203',
        ...(single ? { dong_absent: true } : { building_dong: '101' }) }
    );
    view.rerender(panel(null, { ...info, address: { ...address, unit_ho: null } }));
    expect(screen.queryByText('대장만 다시 확인')).toBeNull();
    expect(screen.getByLabelText('호수')).toBeTruthy();
    noReport();
  });

  it('조회 중에는 기다리고 전유부 층과 해당 동 세대수를 확인하면 필요한 질문만 한다', () => {
    const view = render(panel({status:'pending', message:'대기'}, {register_state:{status:'querying'}}));
    expect(screen.getByText(/건축물대장 확인 중/)).toBeTruthy();
    noReport();
    view.rerender(panel(form));
    const toggle = screen.getByRole('button', {name:/건축물대장을 확인했어요/});
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    fireEvent.click(toggle);
    expect(screen.getByText('12층')).toBeTruthy();
    expect(screen.getByText('이 동 세대수').nextElementSibling?.textContent).toBe('135세대 (표제부 기준)');
    expect(screen.queryByText(/계단실은/)).toBeNull();
    choose('실내와 발코니 사이');
    noReport();
    choose('전체에 닿아요');
    noReport();
    choose('두 곳 이상');
    expect(send).not.toHaveBeenCalled();
    choose('리포트 만들기');
    expect(send).toHaveBeenCalledWith(
      '창호 실내와 발코니 사이 · 스프링클러 전체에 닿아요 · 계단실 두 곳 이상\n이 내용으로 리포트를 만들어 주세요.',
      expect.any(Function),{ review:{revision:'where',answers:{boundary:'inner',sprinkler:'yes',stairs:'multiple'}} }
    );
    view.rerender(panel(form, {has_report:true}));
    noReport();
  });

  it('답변을 수정하면 더 이상 필요 없는 항목은 제출하지 않는다', () => {
    render(panel(form));
    choose('실내와 발코니 사이'); choose('아니요'); choose('고정창'); choose('한 곳'); choose('있어요');
    choose('창호 수정'); choose('바깥 창'); choose('리포트 만들기');
    expect(send).toHaveBeenCalledWith('창호 바깥 창\n이 내용으로 리포트를 만들어 주세요.', expect.any(Function),
      { review:{revision:'where',answers:{boundary:'outer'}} });
  });

  it('도면과 상충하는 답은 리포트로 확정하지 않고, 모른다는 답은 되묻지 않고 전문가 확인으로 넘긴다', () => {
    const view = render(panel({...form,extrinsic_window:true}));
    choose('실내와 발코니 사이');
    noReport();
    choose('다시 답하기'); choose('잘 모르겠어요');
    noReport();
    expect(send).not.toHaveBeenCalled();
    expect(screen.getByRole('heading', { name: '모르는 항목은 전문가와 확인할게요' })).toBeTruthy();
    expect(screen.queryByText('답변 보완하기')).toBeNull();
    expect(screen.queryByText(/확인이 필요해요/)).toBeNull();
    choose('전문가 상담 이어가기');
    expect(send).toHaveBeenCalledWith('창호 잘 모르겠어요\n이 항목을 전문가와 확인하고 싶어요.', expect.any(Function),
      { review: { revision: 'where', answers: { boundary: '_unsure' } } });
    view.rerender(panel({status:'hold',message:'전유부 확인 필요'}));
    expect(screen.getByText('전유부 확인 필요')).toBeTruthy();
    noReport();
  });

  it('동 없는 건물은 라인에서 대장 단계로 넘어가도 정확한 호수만 묻는다', () => {
    render(panel({status:'unit',message:'호수 확인'},{
      register_state: null,
      address:{road_address:'서울 강서구 가상로 10',unit_ho:null,building_identity:{unit_line:'03',dong_absent:true}}
    }));
    noReport();
    expect((screen.getByRole('checkbox', {name:'동 구분이 없어요'}) as HTMLInputElement).checked).toBe(true);
    expect(screen.queryByLabelText('동')).toBeNull();
    expect(screen.queryByText('라인만 알아요')).toBeNull();
    expect((screen.getByLabelText('호수') as HTMLInputElement).value).toBe('');
    fireEvent.change(screen.getByLabelText('호수'),{target:{value:'1203'}});
    choose('건축물대장 확인');
    expect(send).toHaveBeenCalledWith('동 구분이 없어요. 1203호예요. 건축물대장도 확인해 주세요.',
      expect.any(Function),{address_revision:'place',dong_absent:true,unit_ho:'1203'});
  });

  it('라인만 있거나 조회 실패 시 호수 전체를 받아 다시 요청할 수 있다', () => {
    render(panel({status:'unit',message:'동·호수'},{
      register_state:{status:'failed'},
      address:{...session.address,unit_ho:null,building_identity:{unit_line:'03'}}
    }));
    noReport();
    expect(screen.queryByText('라인만 알아요')).toBeNull();
    fireEvent.change(screen.getByLabelText('호수'),{target:{value:'1203'}});
    choose('건축물대장 확인');
    expect(send).toHaveBeenCalledWith('101동 1203호예요. 건축물대장도 확인해 주세요.',
      expect.any(Function),{address_revision:'place',building_dong:'101',unit_ho:'1203'});
  });

  it('호수를 알려 주기 어려우면 대장 없이 검토를 이어가고, 확인하지 못한 것을 알린다', () => {
    const line = {...session.address,unit_ho:null,building_identity:{unit_line:'03'}};
    const view = render(panel({status:'unit',message:'동·호수'},{register_state:null,address:line}));
    expect(screen.getByText(/위반건축물 표시와 이 세대 공사 이력은 확인하지 못한 채로/)).toBeTruthy();
    choose('건축물대장 없이 검토 계속');
    expect(send).toHaveBeenCalledWith('건축물대장 없이 검토를 이어갈게요.',undefined,
      {register_skip:true,address_revision:'place'});
    // 서버가 선택을 받으면 대장 없이 질문을 연다. 층은 고객이 직접 답한다.
    const unchecked = {...form,floor:null,register_unchecked:true,questions:[
      {key:'floor',label:'세대 층',title:'집이 몇 층에 있나요?',when:{},options:[]}]};
    const skipped = {register_state:null,work_detail_revision:'skipped',
      address:{...line,building_identity:{unit_line:'03',register_skipped:true}}};
    view.rerender(panel(unchecked,skipped));
    expect(screen.getByText(/건축물대장 없이 검토해요/)).toBeTruthy();
    expect(screen.getByText('위반 표시·공사 이력 미확인')).toBeTruthy();
    expect(screen.queryByText('건축물대장 없이 검토 계속')).toBeNull();
    expect(screen.getByText('층에 따라 확인할 항목이 달라요.')).toBeTruthy();
    // 마음이 바뀌면 호수를 넣어 대장을 확인할 수 있다.
    choose('대장 확인하기');
    expect(screen.getByLabelText('호수')).toBeTruthy();
    choose('취소');
    fireEvent.change(screen.getByLabelText('세대 층'),{target:{value:'7'}});
    choose('다음');
    expect(screen.getByText(/건축물대장은 확인하지 않았어요/)).toBeTruthy();
    choose('리포트 만들기');
    expect(send).toHaveBeenLastCalledWith('세대 층 7층\n이 내용으로 리포트를 만들어 주세요.',expect.any(Function),
      {review:{revision:'where',answers:{floor:'7'}}});
    // 조회에 실패한 대장이 남아 있어도 질문을 가리지 않는다.
    view.rerender(panel(unchecked,{...skipped,register_state:{status:'failed'}}));
    expect(screen.getByText('집이 몇 층에 있나요?')).toBeTruthy();
  });

  it('대장 없이 이어가다 전문가 확인이 필요해지면 대장을 다시 요구하지 않는다', () => {
    const skipped = {register_state:null,work_detail_revision:'skipped',
      address:{...session.address,unit_ho:null,building_identity:{unit_line:'03',register_skipped:true}}};
    render(panel({status:'hold',message:'선택한 벽의 구조를 전문가와 확인해 주세요.',register_unchecked:true},skipped));
    expect(screen.getByText(/건축물대장 없이 검토해요/)).toBeTruthy();
    expect(screen.queryByText('건축물대장을 확인해 주세요.')).toBeNull();
    expect(screen.getByText('선택한 벽의 구조를 전문가와 확인해 주세요.')).toBeTruthy();
    expect(screen.getByRole('button',{name:'전문가에게 물어보기'})).toBeTruthy();
    expect(screen.queryByText('건축물대장 없이 검토 계속')).toBeNull();
    // 대장을 확인하면 보류가 풀릴 수 있으므로 길은 남긴다.
    choose('대장 확인하기');
    expect(screen.getByLabelText('호수')).toBeTruthy();
  });

  it('대장 조회에 실패했을 때도 건너뛸 수 있고, 조회 중이거나 보류일 때는 건너뛰기를 두지 않는다', () => {
    const view = render(panel({status:'unit',message:'대장'},
      {id:'session',work_enabled:true,register_state:{status:'failed'}}));
    expect(screen.getByRole('button',{name:'대장만 다시 확인'})).toBeTruthy();
    choose('건축물대장 없이 검토 계속');
    expect(send).toHaveBeenCalledWith('건축물대장 없이 검토를 이어갈게요.',undefined,
      {register_skip:true,address_revision:'place'});
    view.rerender(panel({status:'pending',message:'대기'},{register_state:{status:'querying'}}));
    expect(screen.queryByText('건축물대장 없이 검토 계속')).toBeNull();
    view.rerender(panel({status:'hold',message:'전유부 확인 필요'}));
    expect(screen.queryByText('건축물대장 없이 검토 계속')).toBeNull();
    // 위치를 고르기 전에는 서버가 건너뛰기를 받지 않으므로 버튼도 없다.
    view.rerender(panel(null,{register_state:{status:'failed'}}));
    expect(screen.queryByText('건축물대장 없이 검토 계속')).toBeNull();
  });

  it('동이나 선택이 바뀌면 이전 질문의 답변을 버린다', () => {
    const view = render(panel(form));
    choose('바깥 창');
    expect(screen.getByText('리포트 만들기')).toBeTruthy();
    view.rerender(panel({...form,revision:'another'}));
    noReport();
    expect(screen.getByText('어느 창인가요?')).toBeTruthy();
    expect(send).not.toHaveBeenCalled();
  });

  it('층이 없으면 직접 확인한 층만 사용하고 적용되지 않는 질문은 건너뛴다', () => {
    render(panel({...form,floor:null,questions:[form.questions[0]!,
      {key:'floor',label:'세대 층',title:'몇 층인가요?',when:inner,options:[]},
      ...form.questions.slice(1)]}));
    choose('실내와 발코니 사이');
    const floor = screen.getByLabelText('세대 층');
    fireEvent.change(floor,{target:{value:'0'}});
    expect((screen.getByRole('button',{name:'다음'}) as HTMLButtonElement).disabled).toBe(false);
    choose('다음');
    expect(screen.getByRole('alert').textContent).toContain('1부터 200');
    expect(document.activeElement).toBe(floor);
    expect(floor.getAttribute('aria-describedby')).toContain(screen.getByRole('alert').id);
    fireEvent.change(floor,{target:{value:'2'}});
    // 입력한 호수(1203호)와 층이 다르면 막지 않고 한 번만 되묻는다. 같은 값을 다시 내면 받는다.
    choose('다음');
    expect(screen.getByRole('alert').textContent).toBe('입력한 호수는 12층으로 보여요. 2층이 맞으면 다음을 한 번 더 눌러 주세요.');
    choose('다음'); choose('아니요'); choose('리포트 만들기');
    expect(send).toHaveBeenCalledWith(expect.stringContaining('세대 층 2층'),expect.any(Function),
      {review:{revision:'where',answers:{boundary:'inner',floor:'2',sprinkler:'no'}}});
  });
});

describe('지금 필요한 질문', () => {
  it('보기만 바꿀 때는 보내지 않고, 빈 답에는 포커스와 안내를 놓는다', () => {
    render(panel(form));
    // 남은 질문 수가 답에 따라 달라질 때는 '최대 5' 같은 상한을 분모나 막대로 보여 주지 않는다.
    expect(screen.queryByRole('progressbar')).toBeNull();
    expect(screen.getByText('질문 1')).toBeTruthy();
    expect(screen.queryByText(/최대/)).toBeNull();
    expect(screen.getByText('답에 따라 질문이 줄어들 수 있어요')).toBeTruthy();
    choose('다음');
    expect(document.activeElement).toBe(screen.getByRole('radio', { name: '실내와 발코니 사이' }));
    expect(screen.getByRole('alert').textContent).toContain('골라');
    fireEvent.click(screen.getByRole('radio', { name: '바깥 창' }));
    fireEvent.click(screen.getByRole('radio', { name: '실내와 발코니 사이' }));
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getByText('어느 창인가요?')).toBeTruthy();
    expect(send).not.toHaveBeenCalled();
    choose('다음');
    expect(screen.getByText('물이 닿나요?')).toBeTruthy();
    expect(send).not.toHaveBeenCalled();
  });

  it('모른다고 답한 필수 항목 뒤에도 남은 질문을 이어가고, 답을 고치면 리포트로 제출한다', () => {
    render(panel({ ...form, questions: [...form.questions.map(q => ({ ...q, allow_unconfirmed: q.key !== 'boundary' })), {
      key:'history', label:'허가 이력', title:'같은 부위인가요?', when:{}, allow_unconfirmed:false,
      options:[{value:'different', label:'다른 부위예요'}]
    }] }));
    choose('잘 모르겠어요');
    expect(screen.getByText('같은 부위인가요?')).toBeTruthy();
    choose('다른 부위예요');
    noReport();
    expect(send).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: '전문가 상담 이어가기' })).toBeTruthy();
    choose('창호 수정');
    choose('바깥 창');
    expect(screen.getByText('다른 부위예요')).toBeTruthy();
    choose('리포트 만들기');
    expect(send).toHaveBeenCalledWith('창호 바깥 창 · 허가 이력 다른 부위예요\n이 내용으로 리포트를 만들어 주세요.',
      expect.any(Function), {review:{revision:'where', answers:{boundary:'outer',history:'different'}}});
  });

  it('읽지 않은 창호가 있으면 모른다는 답을 도면 확인으로 한 번 넘기고, 그래도 모르면 그대로 받는다', async () => {
    render(panel({ ...form, unread_window_ids: ['a'], questions: [{ ...form.questions[0]!, allow_unconfirmed: false }] }));
    choose('잘 모르겠어요');
    expect(send).toHaveBeenCalledOnce();
    expect(send).toHaveBeenCalledWith('선택한 위치를 도면에서 확인해 주세요.', expect.any(Function));
    expect(screen.getByText('어느 창인가요?')).toBeTruthy();
    await waitFor(() => expect((screen.getByRole('button', { name: '다음' }) as HTMLButtonElement).disabled).toBe(false));
    choose('다음');
    expect(send).toHaveBeenCalledOnce();
    expect(screen.getByRole('button', { name: '전문가 상담 이어가기' })).toBeTruthy();
  });

  it('도면을 다시 읽어 검토 항목이 새로 와도 모른다는 답을 두 번 도면 확인으로 넘기지 않는다', async () => {
    const unread = { ...form, unread_window_ids: ['a'], questions: [{ ...form.questions[0]!, allow_unconfirmed: false }] };
    const view = render(panel(unread));
    choose('잘 모르겠어요');
    expect(send).toHaveBeenCalledOnce();
    await waitFor(() => expect((screen.getByRole('button', { name: '다음' }) as HTMLButtonElement).disabled).toBe(false));
    view.rerender(panel({ ...unread, revision: 'again' }));
    choose('잘 모르겠어요');
    expect(send).toHaveBeenCalledOnce();
    expect(screen.getByRole('button', { name: '전문가 상담 이어가기' })).toBeTruthy();
  });

  it('모르겠다고 직접 적은 답은 되묻지 않고, 모호한 서술은 한 번만 안내한 뒤 그대로 받는다', async () => {
    resolveAnswer.mockResolvedValue(null);
    const view = render(panel({ ...form, questions: [{ ...form.questions[0]!, allow_unconfirmed: false }] }));
    fireEvent.click(screen.getByRole('radio', { name: '직접 적을게요' }));
    fireEvent.change(screen.getByRole('textbox'), { target: { value: '잘 모르겠어요' } });
    choose('다음');
    await screen.findByRole('button', { name: '전문가 상담 이어가기' });
    expect(screen.queryByRole('alert')).toBeNull();
    choose('전문가 상담 이어가기');
    expect(send).toHaveBeenCalledWith('창호 잘 모르겠어요\n이 항목을 전문가와 확인하고 싶어요.', expect.any(Function),
      { review: { revision: 'where', answers: { boundary: 'note:잘 모르겠어요' } } });
    view.rerender(panel({ ...form, revision: 'unsure', questions: [{ ...form.questions[0]!, allow_unconfirmed: false }] }));
    fireEvent.click(screen.getByRole('radio', { name: '직접 적을게요' }));
    fireEvent.change(screen.getByRole('textbox'), { target: { value: '잘 모르는데요' } });
    choose('다음');
    await screen.findByRole('button', { name: '전문가 상담 이어가기' });
    expect(screen.queryByRole('alert')).toBeNull();
    view.rerender(panel({ ...form, revision: 'again', questions: [{ ...form.questions[0]!, allow_unconfirmed: false }] }));
    fireEvent.click(screen.getByRole('radio', { name: '직접 적을게요' }));
    fireEvent.change(screen.getByRole('textbox'), { target: { value: '거실 쪽 큰 창이에요' } });
    choose('다음');
    expect((await screen.findByRole('alert')).textContent).toContain('창밖');
    choose('다음');
    await screen.findByRole('button', { name: '전문가 상담 이어가기' });
  });

  it('공사 범위를 모르면 보수적으로 가정한 리포트로 진행하고, 첫 질문에서 답 없이 리포트를 만들 수는 없다', () => {
    render(panel({ ...form, questions: [
      { key:'scope', label:'공사', title:'발코니 확장 공사인가요?', when:{}, allow_unconfirmed:true,
        options:[{value:'expand',label:'발코니 확장'},{value:'interior',label:'실내 벽만 철거'}] },
      { ...form.questions[1]!, when:{scope:'expand'}, allow_unconfirmed:true }
    ] }));
    expect(screen.queryByText('현재 정보로 리포트 만들기')).toBeNull();
    choose('잘 모르겠어요');
    choose('리포트 만들기');
    expect(send).toHaveBeenCalledWith('공사 잘 모르겠어요\n이 내용으로 리포트를 만들어 주세요.', expect.any(Function),
      { review: { revision: 'where', answers: { scope: '_unsure' } } });
  });

  it('직접 적은 내용은 사용자 요청으로만 보내고 실패해도 초안을 유지한다', async () => {
    render(panel(form));
    fireEvent.click(screen.getByRole('radio', { name: '직접 적을게요' }));
    choose('대화로 보내기');
    const field = screen.getByRole('textbox', { name: '궁금한 점' }) as HTMLTextAreaElement;
    expect(document.activeElement).toBe(field);
    expect(field.getAttribute('aria-describedby')).toContain(screen.getByRole('alert').id);
    expect(send).not.toHaveBeenCalled();
    fireEvent.change(field, {target:{value:'바로 밖에 실외기실이 있어요.'}});
    send.mockImplementationOnce((_, fail: () => void) => fail());
    choose('대화로 보내기');
    expect(send).toHaveBeenCalledWith('창호 질문이에요. 바로 밖에 실외기실이 있어요.', expect.any(Function));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('그대로'));
    expect(field.value).toContain('실외기실');
    noReport();
  });

  it('선택에 대응하는 창호 번호만 질문에 붙이고 주소가 달라지면 초기화한다', () => {
    const js = {
      wall_objects:[{id:'w',wall_type:'NON_LOAD_BEARING'}], window_objects:[{id:'a'}],
      selected_walls:['w'], selected_windows:['a']
    };
    const view = render(panel(form, {judgment_schema:js}));
    expect(view.container.querySelector('.plan-number')?.textContent).toBe('2');
    choose('실내와 발코니 사이');
    view.rerender(panel(form, {work_detail_revision:'next',judgment_schema:{...js,window_objects:[]}}));
    expect(screen.getByText('어느 창인가요?')).toBeTruthy();
    expect(view.container.querySelector('.plan-number')).toBeNull();
  });

  it('조회가 끝나지 않았거나 전유부 검증이 안 된 세대에 과거 질문을 끌어오지 않는다', () => {
    const view = render(panel(form,{register_state:{status:'querying'}}));
    expect(screen.queryByRole('radio')).toBeNull();
    view.rerender(panel(form,{register_state:{status:'completed',verified:false,dong_households:123}}));
    expect(screen.queryByText(/123세대/)).toBeNull();
    expect(screen.queryByRole('radio')).toBeNull();
    noReport();
  });

  it('검증한 값 중 0·없음과 미확인을 구분하고 동 없는 건물에는 세대수로 표시한다', () => {
    const done = {
      register_state:{status:'completed',verified:true,is_violation:false,permit_count:0,dong_households:null},
      address:{unit_ho:'1203',building_identity:{dong_absent:true}}
    };
    // 대화가 다음으로 넘어가고 물을 것이 없으면 완료 안내가 입력창 위를 따라다니지 않는다.
    const view = render(panel(null, done));
    expect(view.container.querySelector('.chat-review')).toBeNull();
    view.rerender(panel(null, done, true));
    fireEvent.click(screen.getByRole('button',{name:/건축물대장을 확인했어요/}));
    expect(screen.getByText('0건')).toBeTruthy();
    expect(screen.getByText('없음')).toBeTruthy();
    expect(screen.getByText('세대수').nextElementSibling?.textContent).toBe('미확인');
    expect(screen.queryByText('이 동 세대수')).toBeNull();
  });
});

describe('벽과 창호를 함께 골랐을 때의 보류', () => {
  const judgment_schema = {
    wall_objects: [{ id: 'w1', wall_type: 'LOAD_BEARING' }], window_objects: [{ id: 'win1' }],
    selected_walls: ['w1'], selected_windows: ['win1']
  };

  it('어느 대상이 왜 보류인지, 나머지는 검토할 수 있는지 보여 준다', () => {
    render(panel({
      status: 'hold', message: '선택한 벽(거실과 주방 사이)은 구조를 전문가와 확인해야 해요.',
      held_targets: [{ kind: 'wall', region_id: 'w1', reason: '내력벽 후보예요', location: '거실과 주방 사이' }],
      reviewable_targets: [{ kind: 'window', region_id: 'win1' }]
    }, { judgment_schema }));
    const held = screen.getByText('전문가 확인이 필요한 곳').parentElement!;
    const rows = [...held.querySelectorAll('li')].map((li) => li.textContent);
    expect(rows).toEqual([
      '1거실과 주방 사이 · 내력벽 후보예요',
      '2창호 · 위 벽을 선택에서 빼고 다시 제출하면 바로 검토해요'
    ]);
    expect(screen.getByText('지금 검토할 수 있는 곳')).toBeTruthy();
    expect(screen.getByRole('button', { name: /전문가/ })).toBeTruthy();
  });

  it('목록이 없는 구 서버의 보류는 안내 문구만 보여 준다', () => {
    render(panel({ status: 'hold', message: '선택한 벽의 구조를 전문가와 확인해 주세요.' }, { judgment_schema }));
    expect(screen.getByText('선택한 벽의 구조를 전문가와 확인해 주세요.')).toBeTruthy();
    expect(screen.queryByText('전문가 확인이 필요한 곳')).toBeNull();
  });
});

describe('서버가 보낸 층 범위', () => {
  it('범위를 벗어나면 서버와 같은 문구로 알린다', () => {
    render(panel({ ...form, floor: null, questions: [
      { key: 'floor', label: '세대 층', title: '몇 층인가요?', when: {}, options: [], min: 1, max: 90 }
    ] }, { address: { road_address: '가상로 10' } }));
    fireEvent.change(screen.getByLabelText('세대 층'), { target: { value: '99' } });
    choose('다음');
    expect(screen.getByRole('alert').textContent)
      .toBe('층수는 1부터 90 사이 숫자로 입력해 주세요. 지하층이거나 층을 모르면 ‘잘 모르겠어요’를 골라 주세요.');
    choose('다음');
    expect(screen.getByRole('alert')).toBeTruthy();
    expect(send).not.toHaveBeenCalled();
  });
});
