// Public `@hermes/plugin-sdk` surface consumed by the Factonio Desktop plugin.
// Mirrors the Hermes Desktop plugin contract (website/docs/developer-guide/desktop-plugin-sdk.md);
// only the exports and members Factonio uses are declared. The host provides the module at runtime.
declare module "@hermes/plugin-sdk" {
  import type { ReactNode } from "react";

  export const ROUTES_AREA: string;
  export const SIDEBAR_NAV_AREA: string;
  export const PALETTE_AREA: string;
  export const PANES_AREA: string;
  export const STATUSBAR_AREAS: { readonly left: string; readonly right: string };
  export const TRANSCRIPT_DIRECTIVE_AREA: string;

  export interface ReadableAtom<T> {
    get(): T;
    subscribe(listener: (value: T) => void): () => void;
  }

  export type NotifyKind = "info" | "success" | "warning" | "error";
  export interface NotifyInput {
    kind: NotifyKind;
    message: string;
    title?: string;
    detail?: string;
  }

  export interface ComposerInsertOptions {
    mode?: "inline" | "block" | "prefix";
  }
  export interface HostComposer {
    insertText(sessionId: string | null, text: string, opts?: ComposerInsertOptions): Promise<boolean>;
    setDraft(sessionId: string | null, text: string): Promise<boolean>;
    getDraft(sessionId: string | null): Promise<string | null>;
    submit(sessionId: string | null, text: string): boolean;
    focus(sessionId: string | null): void;
  }

  export interface Host {
    readonly state: {
      readonly focusedStoredSessionId: ReadableAtom<string | null>;
      readonly focusedSessionId: ReadableAtom<string | null>;
      /** Feature-detected. The agent `ctx.rest` reaches; null when the host cannot name one (then the window's own). */
      readonly focusedSessionOwner?: ReadableAtom<{ readonly connectionId: string; readonly profile: string } | null>;
      /** Feature-detected. The window's own connection and profile. */
      readonly connectionId?: ReadableAtom<string | null>;
      readonly gatewayProfile?: ReadableAtom<string>;
    };
    readonly composer: HostComposer;
    notify(input: NotifyInput): string;
    navigate(route: string): void;
    paneVisibility(paneId: string): ReadableAtom<boolean>;
    revealPane(paneId: string): void;
  }
  export const host: Host;

  export interface PluginRestOptions {
    method?: string;
    body?: unknown;
    timeoutMs?: number;
  }
  export interface PluginOs {
    openExternal(url: string): Promise<boolean>;
    writeClipboard(text: string): Promise<boolean>;
  }
  export interface PluginStorage {
    get<T>(key: string, fallback: T): T;
    set(key: string, value: unknown): void;
  }
  export interface Contribution {
    id: string;
    area: string;
    title?: string;
    order?: number;
    when?: () => boolean;
    enabled?: boolean;
    render?: () => ReactNode;
    data?: unknown;
  }
  export type PluginContribution = Contribution;
  export interface PluginSettingsPage {
    id: string;
    title: string;
    icon?: string;
    order?: number;
    render: () => ReactNode;
  }
  export interface PluginContext {
    readonly source: string;
    register(c: PluginContribution): () => void;
    registerMany(cs: PluginContribution[]): () => void;
    /** Feature-detected: older hosts lack plugin settings pages. */
    registerSettingsPage?: (page: PluginSettingsPage) => () => void;
    rest<T>(path: string, opts?: PluginRestOptions): Promise<T>;
    onDispose(fn: () => void): void;
    readonly os: PluginOs;
    readonly storage: PluginStorage;
  }
  export interface HermesPlugin {
    id: string;
    name?: string;
    register: (ctx: PluginContext) => void;
  }

  export type QueryKey = readonly unknown[];
  export interface QueryFunctionContext {
    queryKey: QueryKey;
    signal: AbortSignal;
  }
  export interface UseQueryOptions<T> {
    queryKey: QueryKey;
    queryFn: (context: QueryFunctionContext) => Promise<T>;
    enabled?: boolean;
    refetchInterval?: number | false;
    retry?: boolean | number;
    staleTime?: number;
  }
  export interface UseQueryResult<T> {
    data: T | undefined;
    dataUpdatedAt: number;
    error: unknown;
    isError: boolean;
    isLoading: boolean;
    isFetching: boolean;
    refetch(): Promise<unknown>;
  }
  export interface QueryClient {
    invalidateQueries(filters: { queryKey: QueryKey }): Promise<void>;
    removeQueries(filters: { queryKey: QueryKey }): void;
  }
  export function useQuery<T>(options: UseQueryOptions<T>): UseQueryResult<T>;
  export function useQueryClient(): QueryClient;
  export function useValue<T>(atom: ReadableAtom<T>): T;

  export interface EmptyStateProps {
    title?: ReactNode;
    description?: ReactNode;
    icon?: ReactNode;
    action?: ReactNode;
  }
  export function EmptyState(props: EmptyStateProps): ReactNode;
}
