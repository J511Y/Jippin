import { Group, Stack, Text } from '@mantine/core';

const STATS = [
  { value: '2007년', label: '행위허가 대행 시작' },
  { value: '25,000건 이상', label: '누적 행위허가 대행' }
];

/** 연도와 실적은 스크롤 위치에 관계없이 처음부터 같은 값으로 보여 준다. */
export function StatBand() {
  return (
    <Group component="dl" gap="xl" mt={0} mb="xl">
      {STATS.map(({ label, value }) => (
        <Stack key={label} gap={4}>
          <Text component="dt" size="sm" c="var(--jippin-brand-copy)">{label}</Text>
          <Text
            component="dd"
            m={0}
            fw={700}
            c="var(--jippin-brand-primary)"
            style={{ fontSize: 'var(--jippin-fz-display)', lineHeight: 1.2 }}
          >
            {value}
          </Text>
        </Stack>
      ))}
    </Group>
  );
}
