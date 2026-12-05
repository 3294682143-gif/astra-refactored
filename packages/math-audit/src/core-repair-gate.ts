/** Shared monotone-repair gate; the domain supplies the physical validator. */
export interface CoreRepairVerdict {
  readonly admitted: boolean;
  readonly reason: string;
}

export class CoreMonotonicRepairGate<Defect, Diff> {
  readonly #validate: (parents: readonly Defect[], children: readonly Defect[], diff: Diff) => CoreRepairVerdict;

  constructor(validate: (parents: readonly Defect[], children: readonly Defect[], diff: Diff) => CoreRepairVerdict) {
    this.#validate = validate;
  }

  check(parentDefects: readonly Defect[], childDefects: readonly Defect[], diff: Diff): CoreRepairVerdict {
    const verdict = this.#validate(parentDefects, childDefects, diff);
    return Object.freeze({ admitted: verdict.admitted === true, reason: String(verdict.reason) });
  }
}
