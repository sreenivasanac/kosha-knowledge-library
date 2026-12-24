/** The title row of a page that is not the library, with the sidebar button on a narrow screen. */
import { Menu } from 'lucide-react';
import type { ReactNode } from 'react';
import { Button } from '@/components/ui/button';
import { setState } from './store';

export function PageHeader({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <header className="mb-4 flex flex-wrap items-center gap-2">
      <Button variant="ghost" className="h-9 px-2 max-sm:h-11 lg:hidden" aria-label="Open the sidebar" onClick={() => setState({ mobileNav: true })}>
        <Menu size={18} />
      </Button>
      <h1 className="text-xl font-semibold tracking-tight">{title}</h1>
      <span className="flex-1" />
      {children}
    </header>
  );
}
