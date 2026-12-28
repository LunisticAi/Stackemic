const ONLINE_TIMEOUT_MS = 5000;

/**
 * Wait until the endpoint reaches its home relay, for 5 seconds at most.
 *
 * The home relay enters the address only once the endpoint reaches it. Without a relay the
 * endpoint still starts, and a later connect reports the failure.
 */
export async function waitOnline(endpoint: {
  online(): Promise<void>;
}): Promise<void> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  await Promise.race([
    endpoint.online().catch(() => undefined),
    new Promise<void>((resolve) => {
      timer = setTimeout(resolve, ONLINE_TIMEOUT_MS);
    }),
  ]);
  clearTimeout(timer);
}
