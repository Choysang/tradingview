import type { ComponentPropsWithoutRef } from 'react';

type Props = ComponentPropsWithoutRef<'table'> & { 'aria-label': string };

export function ScrollableTable(props: Props) {
  return (
    <div className="table-wrap" role="group" aria-label={props['aria-label'] + '滚动区'} tabIndex={0}>
      <table {...props} />
    </div>
  );
}
