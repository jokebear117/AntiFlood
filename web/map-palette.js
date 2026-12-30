// Live, archived and cached PNGs share the published class colors. The UI can
// restyle those classes without rewriting a run or recalculating flood extent.
export const changeColors = [[0, 68, 59], [134, 136, 143]];
export const rainColors = [[201, 209, 224], [165, 177, 203], [121, 136, 172], [82, 91, 138], [47, 44, 85]];

export function displayPalette(bins, colors) {
  if (bins.length !== colors.length) throw new Error("Unexpected map class count");
  const legend = bins.map(([label], index) => [label, colors[index]]);
  const cache = new Map();
  function apply(pixels) {
    for (let i = 0; i < pixels.length; i += 4) {
      if (!pixels[i + 3]) continue;
      const r = pixels[i], g = pixels[i + 1], b = pixels[i + 2];
      const key = (r << 16) | (g << 8) | b;
      let rgb = cache.get(key);
      if (!rgb) {
        // Decoding semi-transparent PNGs can round an RGB channel by one.
        const index = bins.findIndex(([, [red, green, blue]]) =>
          Math.abs(r - red) <= 1 && Math.abs(g - green) <= 1 && Math.abs(b - blue) <= 1);
        if (index < 0) continue;
        rgb = colors[index];
        cache.set(key, rgb);
      }
      pixels[i] = rgb[0];
      pixels[i + 1] = rgb[1];
      pixels[i + 2] = rgb[2];
      pixels[i + 3] = 255;
    }
  }
  return {legend, apply};
}
