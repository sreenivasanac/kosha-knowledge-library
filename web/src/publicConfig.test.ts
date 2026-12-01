import { afterEach, describe, expect, it, vi } from 'vitest';
import { publicConfigQuery, queryClient, refreshPublicConfig, type PublicConfig } from './api';

const config = (has_users: boolean): PublicConfig => ({ app_name: 'Kosha', version: '1', has_users, signups: 'closed', landing: false, demo: null, demo_url: null, links: {} });

afterEach(() => {
  vi.unstubAllGlobals();
  queryClient.clear();
});

describe('refreshPublicConfig', () => {
  // The first-run page does not watch the config, so nothing refetches it for us. The route guards read it
  // with ensureQueryData, which returns an invalidated answer unchanged: without the refresh, the new admin
  // was sent back to "Create the admin account" when the setup guide ended.
  it('replaces a cached "no accounts yet" that no screen is watching', async () => {
    queryClient.setQueryData(publicConfigQuery.queryKey, config(false));
    vi.stubGlobal('fetch', async () => new Response(JSON.stringify(config(true)), { status: 200, headers: { 'content-type': 'application/json' } }));

    await refreshPublicConfig();

    expect((await queryClient.ensureQueryData(publicConfigQuery)).has_users).toBe(true);
  });
});
