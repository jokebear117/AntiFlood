const DISTRICT_NAMES = {
  종로구: "Jongno-gu", 중구: "Jung-gu", 용산구: "Yongsan-gu", 성동구: "Seongdong-gu", 광진구: "Gwangjin-gu",
  동대문구: "Dongdaemun-gu", 중랑구: "Jungnang-gu", 성북구: "Seongbuk-gu", 강북구: "Gangbuk-gu", 도봉구: "Dobong-gu",
  노원구: "Nowon-gu", 은평구: "Eunpyeong-gu", 서대문구: "Seodaemun-gu", 마포구: "Mapo-gu", 양천구: "Yangcheon-gu",
  강서구: "Gangseo-gu", 구로구: "Guro-gu", 금천구: "Geumcheon-gu", 영등포구: "Yeongdeungpo-gu", 동작구: "Dongjak-gu",
  관악구: "Gwanak-gu", 서초구: "Seocho-gu", 강남구: "Gangnam-gu", 송파구: "Songpa-gu", 강동구: "Gangdong-gu",
};
const RR_INITIAL = ["g", "kk", "n", "d", "tt", "r", "m", "b", "pp", "s", "ss", "", "j", "jj", "ch", "k", "t", "p", "h"];
const RR_VOWEL = ["a", "ae", "ya", "yae", "eo", "e", "yeo", "ye", "o", "wa", "wae", "oe", "yo", "u", "wo", "we", "wi", "yu", "eu", "ui", "i"];
// Final consonant as it sounds at the end of a syllable, and as it sounds when it carries over to a following vowel.
const RR_FINAL = ["", "k", "k", "k", "n", "n", "n", "t", "l", "k", "m", "l", "l", "l", "p", "l", "m", "p", "p", "t", "t", "ng", "t", "t", "k", "t", "p", "t"];
const RR_CARRY = ["", "g", "kk", "g", "n", "n", "n", "d", "r", "g", "m", "r", "r", "r", "p", "r", "m", "b", "b", "s", "ss", "", "j", "ch", "k", "t", "p", ""];
function romanize(hangul) {
  const syllables = [...hangul].map(char => {
    const code = char.charCodeAt(0) - 0xAC00;
    return code < 0 || code > 11171 ? null : {initial: Math.floor(code / 588), vowel: Math.floor(code % 588 / 28), final: code % 28};
  });
  let out = "";
  syllables.forEach((s, i) => {
    if (!s) { out += hangul[i]; return; }
    const prev = syllables[i - 1];
    const next = syllables[i + 1];
    let initial = RR_INITIAL[s.initial];
    if (prev && prev.final && s.initial === 11 && prev.final !== 21) initial = RR_CARRY[prev.final];
    else if (prev && s.initial === 5) initial = [4, 8].includes(prev.final) ? "l" : prev.final ? "n" : "r";
    let final = RR_FINAL[s.final];
    if (next && s.final && next.initial === 11 && s.final !== 21) final = "";
    else if (next && next.initial === 5 && s.final === 4) final = "l";
    else if (next && [2, 5, 6].includes(next.initial) && s.final) {
      if (final === "k") final = "ng";
      else if (final === "t") final = "n";
      else if (final === "p") final = "m";
    }
    out += initial + RR_VOWEL[s.vowel] + final;
  });
  return out;
}
const capitalize = (text) => text.charAt(0).toUpperCase() + text.slice(1);
function placeName(name) {
  if (!name || !/[가-힣]/.test(name)) return name ?? "";
  if (DISTRICT_NAMES[name]) return DISTRICT_NAMES[name];
  const dong = /^([가-힣]+?)(\d+(?:[.,·]\d+)*)?(가)?동$/.exec(name);
  if (dong) {
    const numbers = dong[2] ? " " + dong[2].replace(/[.·]/g, ", ") : "";
    return `${capitalize(romanize(dong[1]))}${numbers}${dong[3] ? (numbers ? "" : "-") + "ga" : ""}-dong`;
  }
  if (/^[가-힣]+구$/.test(name)) return capitalize(romanize(name.slice(0, -1))) + "-gu";
  return capitalize(romanize(name));
}
export {placeName, romanize};
