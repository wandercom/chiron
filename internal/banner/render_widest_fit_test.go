package banner

import (
	"fmt"
	"math/rand"
	"regexp"
	"slices"
	"strings"
	"testing"
	"unicode/utf8"
)

// U-chiron-3700-1 regression. The two middle cases used to stop at the
// 71-column terminal's drawing. The outer cases guard the adjacent sizes.
// The full-size widths include the two-space margin on the existing
// TestTheLockupDrawsGlobeAndWordmark fixture.
func TestRenderWidestFit(t *testing.T) {
	for _, tc := range []struct {
		width, height int
		unrestricted  int
		rowWidths     []int
	}{
		{71, 20, 71, []int{0, 13, 46, 70, 70, 69, 68, 67, 67, 0}},
		{72, 20, 72, []int{0, 14, 47, 71, 71, 70, 69, 68, 68, 0}},
		{79, 21, 73, []int{0, 14, 48, 72, 72, 71, 70, 69, 68, 0}},
		{79, 22, 79, []int{0, 13, 28, 49, 74, 73, 72, 72, 71, 70, 0}},
	} {
		t.Run(fmt.Sprintf("%dx%d", tc.width, tc.height), func(t *testing.T) {
			got := plainBanner(tc.width, tc.height, true)
			if widths := bannerRowWidths(got); !slices.Equal(widths, tc.rowWidths) {
				t.Errorf("row widths = %v, want %v", widths, tc.rowWidths)
			}
			if want := plainBanner(tc.unrestricted, 0, true); got != want {
				t.Errorf("got %q, want Render(%d, 0, true) = %q", got, tc.unrestricted, want)
			}
		})
	}
}

// U-chiron-3700-1 preserves both artwork limits. Crossing either minimum
// must switch to the name, and extra width must not enlarge the full drawing.
func TestRenderWidestFitBoundaries(t *testing.T) {
	// The existing TestTheLockupGrowsWithTheTerminal pins the name at 40x24.
	text := plainBanner(40, 24, true)
	line := strings.Trim(text, "\n")
	if !strings.HasPrefix(line, "  ") || strings.TrimSpace(line) == "" ||
		strings.Contains(line, "\n") || len(line) != utf8.RuneCountInString(line) {
		t.Fatalf("expected one indented ASCII name at 40x24, got %q", text)
	}
	smallest := measureUnrestrictedBanner(t, 43)
	full := measureUnrestrictedBanner(t, 75)
	if smallest.rows != 7 || full.rows != 11 {
		t.Fatalf("padded heights at 43 and 75 columns = %d and %d, want 7 and 11", smallest.rows, full.rows)
	}

	for _, tc := range []struct {
		width, height int
		unicode       bool
		want          string
	}{
		{42, 0, true, text},
		{42, 14, true, text},
		{43, 13, true, text},
		{43, 14, true, smallest.plain},
		{79, 13, true, text},
		{79, 22, false, text},
		{200, 0, true, full.plain},
		{200, 22, true, full.plain},
		{12, 10, true, ""},
		{79, 1, true, ""},
		{0, 0, true, ""},
	} {
		if got := plainBanner(tc.width, tc.height, tc.unicode); got != tc.want {
			t.Errorf("Render(%d, %d, %t) = %q, want %q", tc.width, tc.height, tc.unicode, got, tc.want)
		}
	}
}

// U-chiron-3700-1 requires the widest drawing whose padded rows fit in
// half the terminal. A narrower drawing can satisfy every size bound.
func TestRenderWidestFitSeeded(t *testing.T) {
	// Two spaces of indent, 40 to 72 columns of artwork and one spare
	// column. Render each unrestricted candidate only once for all 500 calls.
	var drawings []unrestrictedBanner
	for w := 43; w <= 75; w++ {
		drawings = append(drawings, measureUnrestrictedBanner(t, w))
	}

	for seed := int64(1); seed <= 10; seed++ {
		rng := rand.New(rand.NewSource(seed))
		for action := 1; action <= 50; action++ {
			width, height := 43+rng.Intn(48), 14+rng.Intn(11)
			// The last qualifying drawing in ascending width order wins.
			var best unrestrictedBanner
			for _, d := range drawings {
				if d.width <= width && d.rows <= height/2 {
					best = d
				}
			}
			if best.plain == "" {
				t.Fatalf("seed %d action %d: no unrestricted drawing fits %dx%d", seed, action, width, height)
			}
			if got := plainBanner(width, height, true); got != best.plain {
				t.Errorf("seed %d action %d: Render(%d, %d, true) differs from Render(%d, 0, true), row widths %v, want %v",
					seed, action, width, height, best.width, bannerRowWidths(got), bannerRowWidths(best.plain))
			}
		}
	}
}

type unrestrictedBanner struct {
	width, rows int
	plain       string
}

func measureUnrestrictedBanner(t *testing.T, width int) unrestrictedBanner {
	t.Helper()
	out := plainBanner(width, 0, true)
	rows := strings.Split(out, "\n")
	if len(rows) < 7 || len(rows) > 11 || rows[0] != "" || rows[len(rows)-1] != "" || strings.TrimSpace(out) == "" {
		t.Fatalf("Render(%d, 0, true) should have five to nine artwork rows and two blank rows, got %q", width, rows)
	}
	for _, row := range rows[1 : len(rows)-1] {
		if row != "" && (!strings.HasPrefix(row, "  ") || utf8.RuneCountInString(row) >= width) {
			t.Fatalf("Render(%d, 0, true) lost a horizontal margin in %q", width, row)
		}
	}
	return unrestrictedBanner{width, len(rows), out}
}

// Terminal color is irrelevant to fit. Preserve every space, glyph and newline.
var bannerSGR = regexp.MustCompile(`\x1b\[[0-9;:]*m`)

func plainBanner(width, height int, unicode bool) string {
	return bannerSGR.ReplaceAllString(Render(width, height, unicode), "")
}

func bannerRowWidths(out string) []int {
	rows := strings.Split(out, "\n")
	widths := make([]int, len(rows))
	for i, row := range rows {
		// The banner's block characters and spaces each occupy one cell.
		widths[i] = utf8.RuneCountInString(row)
	}
	return widths
}
