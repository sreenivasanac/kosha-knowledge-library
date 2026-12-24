/** Small shared pieces: key hints, the modal shell, inline notices. */
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Kbd } from '@/components/ui/kbd';
import { useQuery } from '@tanstack/react-query';
import { useEffect, useId, useMemo, useRef, useState, type ReactElement, type ReactNode } from 'react';
import { AlertDialog, AlertDialogContent, AlertDialogTitle } from '@/components/ui/alert-dialog';
import { Dialog, DialogContent, DialogTitle } from '@/components/ui/dialog';
import { Field, FieldContent, FieldDescription, FieldLabel } from '@/components/ui/field';
import { Switch } from '@/components/ui/switch';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { cn } from '@/lib/utils';
import { setPageHandlers } from './actions';
import { ApiError, keybindingsQuery, useIsDemo } from './api';
import { PASSWORD_MIN_LENGTH } from './constants';
import { formatKeys, resolveBindings, type Bindings } from './keymap';
import { passwordHint } from './setupSteps';
import { closeOverlay, isDemoRefusal, toast, toastError } from './store';

export const IS_MAC = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform);

/** The keys in force: defaults with the user's remaps from the server on top. */
export function useBindings(): Bindings {
  const { data } = useQuery(keybindingsQuery);
  // Stable until the remaps change: the key listener keeps its half-typed sequence across renders.
  return useMemo(() => resolveBindings(data ?? {}), [data]);
}

/** Gives actions their meaning on this page while the calling component is on it. One component at a time. */
export function usePageHandlers(handlers: Record<string, () => void>) {
  // Every render: the handlers close over what is on screen now.
  useEffect(() => {
    setPageHandlers(handlers);
    return () => setPageHandlers({});
  });
}

/** `Star (s)`: a tooltip that always names the action's current key. */
export function useHint() {
  const bindings = useBindings();
  return (label: string, actionId: string) => `${label} (${formatKeys(bindings[actionId], IS_MAC)})`;
}

/**
 * The tooltip of an icon button: what it does and the key that does it now. It wraps the
 * control itself, shows on hover and on keyboard focus, and replaces a native `title`.
 */
export function Hint({ label, action, children }: { label: string; action: string; children: ReactElement<Record<string, unknown>> }) {
  const bindings = useBindings();
  return (
    // Esc closes the tooltip and still reaches the page, so one press closes the drawer under a focused button as before.
    <Tooltip onOpenChange={(open, details) => !open && details.reason === 'escape-key' && details.allowPropagation()}>
      <TooltipTrigger render={children} />
      <TooltipContent>
        {label}
        <Keys keys={bindings[action]} />
      </TooltipContent>
    </Tooltip>
  );
}

export function Keys({ keys }: { keys: string }) {
  return (
    <span className="inline-flex items-center gap-1">
      {formatKeys(keys, IS_MAC)
        .split(' ')
        .map((part, i) =>
          part === 'or' ? (
            <span key={i} className="text-xs text-ink-3">
              or
            </span>
          ) : (
            <Kbd key={i}>
              {part}
            </Kbd>
          ),
        )}
    </span>
  );
}

/**
 * The modal shell over shadcn's Dialog (Base UI): focus trap, Esc, the backdrop
 * and scroll lock come from it. Closing it always clears the store's overlay.
 * `alert` makes it an alert dialog: for a confirmation, where a click outside must not dismiss.
 */
export function Modal({ label, children, className, alert }: { label: string; children: ReactNode; className?: string; alert?: boolean }) {
  const popup = useRef<HTMLDivElement>(null);
  const [Root, Content, Title] = alert ? [AlertDialog, AlertDialogContent, AlertDialogTitle] : [Dialog, DialogContent, DialogTitle];
  return (
    <Root
      open
      onOpenChange={(open, details) => {
        if (open) return;
        // This Esc is used up by the dialog: it must not also reach the page's key listener and close the drawer under it.
        if (details.reason === 'escape-key') details.event.stopPropagation();
        closeOverlay();
      }}
    >
      <Content
        ref={popup}
        // The field or main button is what should have the focus, not the Close button that comes first.
        initialFocus={() => popup.current?.querySelector<HTMLElement>('[data-autofocus]') ?? true}
        {...(alert ? {} : { showCloseButton: false })}
        // A column (and a form inside it likewise), so a dialog's body can be the one part that scrolls while its header and footer stay in view.
        className={cn('top-[10vh] flex max-h-[80vh] flex-col [&>form]:flex [&>form]:min-h-0 [&>form]:flex-1 [&>form]:flex-col w-[min(40rem,calc(100vw-1.5rem))] max-w-none! translate-y-0 overflow-hidden border border-line bg-surface p-0 text-base text-ink shadow-pop ring-0', className)}
      >
        <Title className="sr-only">{label}</Title>
        {children}
      </Content>
    </Root>
  );
}

/** Says plainly that a screen needs something this server does not have yet. */
export function Unavailable({ what }: { what: string }) {
  const demo = useIsDemo();
  return <p className="rounded-md border border-dashed border-line px-3 py-2 text-sm text-ink-2">{what} is not available {demo ? 'in the demo' : 'on this server yet'}.</p>;
}

/** An error, with a retry when one is given. With `what`, a 404 is read as "this server does not have the endpoint yet". */
export function ErrorNote({ error, retry, what }: { error: unknown; retry?: () => void; what?: string }) {
  if (what && error instanceof ApiError && (error.status === 404 || error.status === 405 || error.code === 'demo')) return (
      // Announced like the error it stands in for: it often appears after a button press.
      <div role="alert">
        <Unavailable what={what} />
      </div>
    );
  return (
    <div role="alert" className="flex items-center gap-3 rounded-md border border-danger/40 px-3 py-2 text-sm text-danger">
      <span>{error instanceof Error ? error.message : String(error)}</span>
      {retry && (
        <Button variant="outline" className="max-sm:h-11" onClick={retry}>
          Try again
        </Button>
      )}
    </div>
  );
}

/** The bookmark-ribbon mark. `size` is the square's side in pixels. */
export function Logo({ size = 24 }: { size?: number }) {
  return (
    <span aria-hidden data-logo className="grid shrink-0 place-items-center bg-primary" style={{ width: size, height: size, borderRadius: size * 0.25 }}>
      <span className="bg-mark [clip-path:polygon(0_0,100%_0,100%_100%,50%_72%,0_100%)]" style={{ width: size * 0.34, height: size * 0.58 }} />
    </span>
  );
}

export function Card({ title, children, id }: { title: string; children: ReactNode; id?: string }) {
  return (
    <section id={id} className="space-y-3 rounded-lg border border-line bg-surface p-4">
      <h2 className="font-semibold">{title}</h2>
      {children}
    </section>
  );
}

/** A setting that is on or off: the shadcn switch, with its label and a line of help beside it. */
export function Toggle({ label, help, checked, onChange, disabled }: { label: string; help: string; checked: boolean; onChange: (v: boolean) => void; disabled?: boolean }) {
  const id = useId();
  return (
    <Field orientation="horizontal" data-disabled={disabled || undefined} className="gap-3">
      <Switch id={id} checked={checked} disabled={disabled} onCheckedChange={(v) => onChange(v)} aria-describedby={`${id}-help`} className="mt-0.5" />
      <FieldContent className="gap-0">
        <FieldLabel htmlFor={id}>{label}</FieldLabel>
        <FieldDescription id={`${id}-help`}>{help}</FieldDescription>
      </FieldContent>
    </Field>
  );
}

/** A new-password field with the length rule and a strength hint under it. */
export function NewPasswordField({ label = 'Password', name = 'password', value, onChange }: { label?: string; name?: string; value: string; onChange: (v: string) => void }) {
  const hint = passwordHint(value, PASSWORD_MIN_LENGTH);
  const tone = ['bg-danger', 'bg-danger', 'bg-mark', 'bg-ok'][hint.level];
  return (
    <label className="grid gap-1 text-sm font-medium">
      {label}
      <Input name={name} type="password" autoComplete="new-password" required minLength={PASSWORD_MIN_LENGTH} className="h-10" value={value} onChange={(e) => onChange(e.target.value)} aria-describedby={`${name}-hint`} />
      <span id={`${name}-hint`} className="flex items-center gap-2 text-xs font-normal text-ink-2">
        {/* The text says it; the three bars only show how far along the password is. */}
        <span aria-hidden className="flex gap-0.5">
          {[1, 2, 3].map((n) => (
            <span key={n} className={`h-1 w-5 rounded-full ${value && hint.level >= n ? tone : 'bg-line'}`} />
          ))}
        </span>
        {value ? hint.text : `At least ${PASSWORD_MIN_LENGTH} characters.`}
      </span>
    </label>
  );
}

/**
 * Runs one request for a form: `busy` while it runs, and `error` to show next
 * to the form (ErrorNote turns a missing endpoint into a plain sentence). A
 * refusal from the demo server becomes a toast instead.
 */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  async function run<T>(work: () => Promise<T>, done?: string): Promise<T | undefined> {
    setBusy(true);
    setError(null);
    try {
      const result = await work();
      if (done) toast(done);
      return result;
    } catch (e) {
      if (isDemoRefusal(e)) toastError(e);
      else setError(e);
    } finally {
      setBusy(false);
    }
  }
  return { run, busy, error, clear: () => setError(null) };
}

export const copyText = (text: string, what: string) => navigator.clipboard.writeText(text).then(() => toast(`Copied ${what}`), () => toast('The browser blocked copying', { error: true }));

/** A value to copy (an address, a token, a link), with its Copy button. `data-secret` marks it for hiding in screenshots. */
export function CopyRow({ value, what }: { value: string; what: string }) {
  return (
    <div className="flex items-center gap-2 rounded-md bg-sunken px-3 py-2 text-sm">
      <code data-secret className="min-w-0 flex-1 [overflow-wrap:anywhere]">
        {value}
      </code>
      <Button variant="outline" type="button" className="shrink-0 max-sm:h-11" onClick={() => void copyText(value, what)}>
        Copy
      </Button>
    </div>
  );
}
