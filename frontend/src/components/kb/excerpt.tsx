import type { ExcerptPiece } from "@/lib/kb/api";

/** The part of an entry's body a search found, with the words it looked for marked. */
export function Excerpt({ pieces }: { pieces: ExcerptPiece[] }) {
  return (
    <p className="mt-1 max-w-prose text-sm font-normal whitespace-normal text-muted-foreground">
      {pieces.map((piece, i) =>
        piece.match ? (
          <mark key={i} className="rounded-sm bg-amber/30 px-0.5 text-foreground">
            {piece.text}
          </mark>
        ) : (
          <span key={i}>{piece.text}</span>
        ),
      )}
    </p>
  );
}
