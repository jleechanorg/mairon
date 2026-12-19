/** Coalesce automatic and manual discovery while a request is in flight. */
export class LaneDiscoveryFlight {
  #active: AbortController | null = null;

  begin(): AbortController | null {
    if (this.#active) return null;
    const request = new AbortController();
    this.#active = request;
    return request;
  }

  owns(request: AbortController): boolean { return this.#active === request; }

  finish(request: AbortController): void {
    if (this.owns(request)) this.#active = null;
  }

  cancel(): void {
    const request = this.#active;
    this.#active = null;
    request?.abort();
  }
}

// The live proxy has taken 17s on a valid discovery. A send or a long-poll
// still uses its own existing deadline in api.ts.
export const LANE_DISCOVERY_DEADLINE_MS = 20_000;
