import { cleanup, fireEvent, render, screen, waitFor } from '@/test-utils';
import { afterEach, describe, expect, it } from 'vitest';

import { FLOORPLAN_SAMPLES, FloorplanSampleGuide } from './FloorplanSampleGuide';

afterEach(cleanup);

describe('FloorplanSampleGuide (단위세대 평면도 예시 안내)', () => {
  it('같은 사진의 전체와 잘린 부분을 나란히 보여 주고 전체만 확대한다', () => {
    render(<FloorplanSampleGuide />);

    const thumbs = screen.getAllByRole('button', { name: /크게 보기$/ });
    expect(thumbs).toHaveLength(1);
    const imgs = screen
      .getByTestId('floorplan-sample-guide')
      .querySelectorAll('img');
    expect(Array.from(imgs).map((img) => img.getAttribute('src'))).toEqual(
      [FLOORPLAN_SAMPLES[0].thumb, FLOORPLAN_SAMPLES[0].thumb]
    );
    expect(screen.getByText('집 전체가 선명해요')).toBeTruthy();
    expect(screen.getByText('일부가 잘렸어요')).toBeTruthy();
    expect(imgs[1]?.closest('[data-crop]')).toBeTruthy();
    // 닫혀 있을 때는 라이트박스가 없다.
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('썸네일을 누르면 확대 라이트박스가 열리고, 닫기로 닫힌다', async () => {
    render(<FloorplanSampleGuide />);

    fireEvent.click(
      screen.getByRole('button', { name: '집 전체가 선명한 촬영 예시 크게 보기' })
    );
    expect(await screen.findByRole('dialog')).toBeTruthy();
    // 확대 원본(1600px)과 캡션이 실린다.
    await waitFor(() =>
      expect(screen.getAllByAltText(FLOORPLAN_SAMPLES[0].alt).length).toBeGreaterThan(0)
    );
    expect(screen.getByText(FLOORPLAN_SAMPLES[0].description)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '닫기' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });
});
