import type { Verdict } from "../api/today";

type Props = {
  disabled?: boolean;
  onSelect: (verdict: Verdict) => void;
};

export default function VerdictButtons({ disabled, onSelect }: Props) {
  return (
    <div className="verdict-buttons">
      <button
        type="button"
        className="verdict-btn skip"
        disabled={disabled}
        onClick={() => onSelect("skip")}
        data-tip="Finish this clip and never show it again · S"
        data-tip-align="start"
      >
        <span className="verdict-name">Skip</span>
        <span className="verdict-note">not for me · never again</span>
      </button>
      <button
        type="button"
        className="verdict-btn keep"
        disabled={disabled}
        onClick={() => onSelect("keep")}
        data-tip="Finish this clip and bring it back another day (up to 3 times) · K"
      >
        <span className="verdict-name">Keep</span>
        <span className="verdict-note">good one · bring it back</span>
      </button>
    </div>
  );
}
