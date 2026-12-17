import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@/test-utils';
import type { ReviewForm, SessionResponse } from '@/lib/sessions/api';
import { ChatActionsProvider } from './chat-actions';
import { ReviewPanel } from './ReviewPanel';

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

function panel(review: ReviewForm | null, changes: Record<string, unknown> = {}) {
  return (
    <ChatActionsProvider value={{
      sessionId:'session', busy:false, sendMessage:send,
      session:{ ...session, review_form: review, ...changes } as SessionResponse
    }}>
      <ReviewPanel />
    </ChatActionsProvider>
  );
}

afterEach(() => { cleanup(); vi.resetAllMocks(); });
const choose = (name: string) => fireEvent.click(screen.getByRole('button', {name}));
const noReport = () => expect(screen.queryByText('리포트 만들기')).toBeNull();

describe('대장 확인과 선택 부위 검토', () => {
  it('조회 중에는 기다리고 전유부 층과 해당 동 세대수를 확인하면 필요한 질문만 한다', () => {
    const view = render(panel({status:'pending', message:'대기'}, {register_state:{status:'querying'}}));
    expect(screen.getByText(/건축물대장 확인 중/)).toBeTruthy();
    noReport();
    view.rerender(panel(form));
    expect(screen.getByText(/전유부 확인 · 12층 · 표제부 기준 이 동 135세대/)).toBeTruthy();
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

  it('불명확하거나 도면과 상충하는 답을 리포트로 확정하지 않는다', () => {
    const view = render(panel({...form,extrinsic_window:true}));
    choose('실내와 발코니 사이');
    noReport();
    choose('다시 답하기'); choose('잘 모르겠어요');
    noReport();
    expect(send).not.toHaveBeenCalled();
    choose('전문가 상담');
    expect(send).toHaveBeenCalledWith('전문가 확인을 받고 싶어요.');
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
    expect((screen.getByRole('button',{name:'다음'}) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(floor,{target:{value:'2'}});
    choose('다음'); choose('아니요'); choose('리포트 만들기');
    expect(send).toHaveBeenCalledWith(expect.stringContaining('세대 층 2층'),expect.any(Function),
      {review:{revision:'where',answers:{boundary:'inner',floor:'2',sprinkler:'no'}}});
  });
});
