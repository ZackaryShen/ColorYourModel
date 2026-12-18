export function term(name:string) {
  const key = name.normalize("NFKC").toLowerCase().trim();
  // Preserve all qualifiers (including left/right and front/rear).
  if (/^(边撑|侧支架)$/.test(key)) return "侧支架";
  if (/^(坐垫|座垫|座椅|车座)$/.test(key)) return "座垫";
  if (/^(左|右)?(握拳的手|拳头)$/.test(key)) return key.replace("握拳的手","拳头");
  if (/^(手|脚|头|腿|颈|腰|脸|背|胸)部$/.test(key)) return key.slice(0,1);
  return key;
}

// Exclude mechanical link names that contain an anatomical word.
export function limb(name:string) {
  const s=term(name);
  if (/\b(swingarm|swing arm|control arm|wiper arm|bracket|mount|socket|coupler|connector|interface)\b/.test(s)) return;
  if (/^(左|右)?(手|拳头|手腕|手掌|手指|张开的手|张开的手掌|前臂|上臂|手臂|小臂|袖口|衣袖|手肘|肘部|手套|上肢)$|\b(arm|forearm|fist|hand|wrist|sleeve|elbow|glove)\b/.test(s)) return "arm";
  if (/^(左|右)?(脚|鞋|靴子?|脚掌|踝部|脚踝|腿|小腿|大腿|裤腿|膝部|膝盖|下肢)$|\b(leg|calf|ankle|shoe|boot|foot|thigh|knee)\b/.test(s)) return "leg";
}

export function qualifiedLimb(name:string) {
  const direction=/^(?:身体|侧面|左前|右前|左后|右后|左侧|右侧|前侧|后侧|内侧|外侧|左|右|前|后)[的\s]*/;
  let label=name.normalize("NFKC").trim().toLowerCase().replace(/(?:[的\s]*(?:左侧|右侧|前侧|后侧|内侧|外侧))$/, "");
  while (direction.test(label)) {
    const family = limb(label);
    if (family) return family;
    label=label.replace(direction, "");
  }
  return limb(label) ?? (label === "upper limb" ? "arm" : label === "lower limb" ? "leg" : undefined);
}
