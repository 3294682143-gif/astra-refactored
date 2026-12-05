/** Domain-neutral effect gate with explicit cache policy and R-3 unknown latch. */
export interface CoreEffectAdmission {
  readonly status: "ADMITTED" | "CACHED";
  readonly key: string;
  readonly receipt?: unknown;
}

export interface CoreEffectRecord {
  readonly key: string;
  readonly outcome: string;
  readonly receipt: unknown;
}

export class CoreEffectGate<Action = unknown, Receipt = unknown> {
  readonly toolCacheable: (action: Action) => boolean;
  readonly #cache = new Map<string, Receipt>();
  readonly #records: CoreEffectRecord[] = [];
  readonly #maxRecords: number;
  #unknown = false;

  constructor(options: { toolCacheable?: (action: Action) => boolean; maxRecords?: number } = {}) {
    this.toolCacheable = options.toolCacheable ?? (() => true);
    this.#maxRecords = options.maxRecords ?? 256;
  }

  admit(key: string, action: Action): CoreEffectAdmission {
    if (this.#unknown) throw new Error("OUTCOME_UNKNOWN");
    if (this.#records.length >= this.#maxRecords) throw new Error("BUDGET_OVERRUN");
    const cacheable = this.toolCacheable(action);
    if (cacheable && this.#cache.has(key)) {
      return { status: "CACHED", key, receipt: this.#cache.get(key) };
    }
    return { status: "ADMITTED", key };
  }

  settle(key: string, outcome: string, receipt: Receipt, action: Action): CoreEffectRecord {
    if (this.#unknown) throw new Error("OUTCOME_UNKNOWN");
    if (this.#records.length >= this.#maxRecords) throw new Error("BUDGET_OVERRUN");
    const record = Object.freeze({ key, outcome, receipt });
    this.#records.push(record);
    if (outcome === "OUTCOME_UNKNOWN") this.#unknown = true;
    else if (this.toolCacheable(action)) this.#cache.set(key, receipt);
    return record;
  }

  locked(): boolean {
    return this.#unknown;
  }

  records(): readonly CoreEffectRecord[] {
    return Object.freeze([...this.#records]);
  }
}
