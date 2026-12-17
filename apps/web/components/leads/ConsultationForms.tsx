'use client';

import {
  createContext, useCallback, useContext, useEffect, useId, useState, type ReactNode
} from 'react';

type Scope = {
  current?: string;
  activate: (id: string) => void;
  remove: (id: string) => void;
};

const OpenConsultation = createContext<Scope | null>(null);

/** 한 대화에서 신청 폼은 하나씩 연다. 다른 폼을 열어도 입력은 각 폼 안에 남는다. */
export function ConsultationForms({ children }: { children: ReactNode }) {
  const [open, setOpen] = useState<string[]>([]);
  const activate = useCallback((id: string) => {
    setOpen((ids) => ids.at(-1) === id ? ids : [...ids.filter((key) => key !== id), id]);
  }, []);
  const remove = useCallback((id: string) => {
    setOpen((ids) => ids.filter((key) => key !== id));
  }, []);
  return (
    <OpenConsultation.Provider value={{ current: open.at(-1), activate, remove }}>
      {children}
    </OpenConsultation.Provider>
  );
}

export function useConsultationSlot() {
  const id = useId();
  const scope = useContext(OpenConsultation);
  const activate = scope?.activate;
  const remove = scope?.remove;
  useEffect(() => {
    activate?.(id);
    return () => remove?.(id);
  }, [activate, id, remove]);
  return { active: !scope || scope.current === id, open: () => activate?.(id) };
}
