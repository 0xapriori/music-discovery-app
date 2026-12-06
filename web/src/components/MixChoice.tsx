import type { Mix } from "../api/types";

export const MIX_OPTIONS: { value: Mix; label: string; description: string }[] = [
  { value: "balanced", label: "Balanced", description: "Some names you may know, most you probably don't." },
  { value: "deep", label: "Deep cuts", description: "Mostly small artists with few listeners." },
  { value: "safe", label: "Safer picks", description: "Artists with a following, closer to what you already love." },
];

export const mixLabel = (m: Mix) => MIX_OPTIONS.find((o) => o.value === m)?.label ?? m;

interface Props {
  value: Mix;
  onChange: (m: Mix) => void;
  legend: string;
  disabled?: boolean;
  name: string;
}

export function MixChoice({ value, onChange, legend, disabled, name }: Props) {
  return (
    <fieldset disabled={disabled}>
      <legend className="text-[0.9375rem] font-semibold">{legend}</legend>
      <div className="mt-3 overflow-hidden rounded-2xl border border-line bg-card">
        {MIX_OPTIONS.map((o, i) => {
          const checked = o.value === value;
          return (
            <label
              key={o.value}
              className={`flex min-h-[44px] cursor-pointer items-start gap-3 px-4 py-3.5 ${i ? "border-t border-line" : ""} has-[:focus-visible]:outline has-[:focus-visible]:outline-[3px] has-[:focus-visible]:-outline-offset-[3px] has-[:focus-visible]:outline-stock`}
            >
              <input
                type="radio"
                name={name}
                value={o.value}
                checked={checked}
                onChange={() => onChange(o.value)}
                className="peer sr-only"
              />
              <span
                aria-hidden="true"
                className={`mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full border-2 ${checked ? "border-stock" : "border-muted/60"}`}
              >
                {checked ? <span className="h-2.5 w-2.5 rounded-full bg-stock" /> : null}
              </span>
              <span className="min-w-0">
                <span className="block font-semibold">{o.label}</span>
                <span className="block text-sm leading-snug text-muted">{o.description}</span>
              </span>
            </label>
          );
        })}
      </div>
    </fieldset>
  );
}
