/** Shared bounded, three-role R0 panel with domain-injected fail-closed parser. */
export interface CoreR0Review {
  readonly role: string;
  readonly verdict: "PASS" | "ISSUES";
  readonly feedback: string;
  readonly revision: number;
}

export class CoreR0PanelSession {
  readonly #roles: readonly string[];
  readonly #parse: (text: string) => "PASS" | "ISSUES";
  readonly #maxRevisions: number;
  readonly #reviews: CoreR0Review[] = [];
  #revision = 0;

  constructor(options: {
    roles: readonly string[];
    parse: (text: string) => "PASS" | "ISSUES";
    maxRevisions: number;
  }) {
    if (options.roles.length === 0 || options.maxRevisions < 0) throw new RangeError("r0 options");
    this.#roles = Object.freeze([...options.roles]);
    this.#parse = options.parse;
    this.#maxRevisions = options.maxRevisions;
  }

  async reviewRound(generate: (role: string, revision: number) => Promise<string> | string):
    Promise<{ approved: boolean; exhausted: boolean; feedback: Record<string, string> }> {
    const feedback: Record<string, string> = {};
    let approved = true;
    for (const role of this.#roles) {
      const text = await generate(role, this.#revision);
      const verdict = this.#parse(text);
      approved = approved && verdict === "PASS";
      if (verdict === "ISSUES") feedback[role] = text.trim().slice(0, 1200);
      this.#reviews.push(Object.freeze({ role, verdict, feedback: text, revision: this.#revision }));
    }
    if (approved) return { approved: true, exhausted: false, feedback };
    if (this.#revision >= this.#maxRevisions) return { approved: false, exhausted: true, feedback };
    this.#revision += 1;
    return { approved: false, exhausted: false, feedback };
  }

  revision(): number {
    return this.#revision;
  }

  reviews(): readonly CoreR0Review[] {
    return Object.freeze([...this.#reviews]);
  }
}
