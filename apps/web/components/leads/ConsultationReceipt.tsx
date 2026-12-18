'use client';

import { Text } from '@mantine/core';
import { IconCircleCheck } from '@tabler/icons-react';
import { useEffect, useRef } from 'react';

import type { PlanTarget } from '@/lib/sessions/plan-selection';

export type ConsultationSummary = {
  address?: string;
  linked: boolean;
  plan: boolean;
  targets: PlanTarget[];
  verdict?: string;
};

export type Receipt = {
  attachments?: { id: string; file_name: string | null }[];
  phone: string;
  summary: ConsultationSummary;
};

export function maskedPhone(value: string) {
  const digits = value.replace(/\D/g, '');
  if (digits.length < 9) return '';
  const prefix = digits.startsWith('02') ? 2 : 3;
  return digits.slice(0, prefix) + '-' + '*'.repeat(digits.length - prefix - 4) + '-' + digits.slice(-4);
}

export function ConsultationDetails({ summary }: { summary: ConsultationSummary }) {
  const { address, linked, plan, targets, verdict } = summary;
  const about = [
    linked ? '사전검토' : null, plan ? '도면 1장 (첨부 가능 시)' : null,
    targets.length ? `선택 ${targets.length}곳` : null, verdict
  ].filter(Boolean).join(' · ');
  if (!address && !about) return null;
  return (
    <div className="consult-details">
      {address && <Text size="sm">{address}</Text>}
      {about && <Text size="sm">{about}</Text>}
      {!!targets.length && (
        <ol aria-label="상담할 곳">
          {targets.map(({ number, label }) => (
            <li className="plan-target" key={number}>
              <span className="plan-number">{number}</span>{label}
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

/** 입력한 이름·전화번호 원문·메모를 접수 완료 화면이나 브라우저 저장소에 남기지 않는다. */
export function ConsultationReceipt({ receipt, titleId }: { receipt: Receipt; titleId?: string }) {
  const ref = useRef<HTMLHeadingElement>(null);
  useEffect(() => { ref.current?.focus(); }, []);
  return (
    <div className="consult-receipt" role="status">
      <Text component="h3" id={titleId} ref={ref} tabIndex={-1} fw={600} size="lg" lh={1.5}>
        <IconCircleCheck size={20} aria-hidden /> 상담을 신청했어요
      </Text>
      <Text size="sm">영업일 기준 1일 안에 전화드려요.</Text>
      {receipt.phone && <Text size="sm" fw={600}>연락처 · {receipt.phone}</Text>}
      <ConsultationDetails summary={{ ...receipt.summary, plan: false }} />
      {receipt.attachments && (receipt.attachments.length ? (
        <ul aria-label="함께 전달한 파일">{receipt.attachments.map((file, index) => (
          <li key={file.id}>{file.file_name || `첨부 ${index + 1}`}</li>
        ))}</ul>
      ) : <Text size="sm">함께 전달한 파일이 없어요.</Text>)}
    </div>
  );
}
