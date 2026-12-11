//! The key one entry AS SHOWN is named by in the reader's ledger (`knowledge-whole`): BLAKE2b with an
//! 8-byte digest over `fqn + "\n" + content_hash`, sixteen hex characters. graph-service matches the
//! `held` list a Read sends against `ai_council_shared.knowledge_redelivery.delivery_key`, so the two
//! must agree to the bit — a key that differs holds nothing, and the reader is sent every body again.
//!
//! BLAKE2b (RFC 7693) is written here rather than taken from a crate: the program carries no hash
//! of this family, and the digest is a few dozen lines. Unkeyed, one digest length.

const IV: [u64; 8] = [
    0x6a09_e667_f3bc_c908,
    0xbb67_ae85_84ca_a73b,
    0x3c6e_f372_fe94_f82b,
    0xa54f_f53a_5f1d_36f1,
    0x510e_527f_ade6_82d1,
    0x9b05_688c_2b3e_6c1f,
    0x1f83_d9ab_fb41_bd6b,
    0x5be0_cd19_137e_2179,
];

const SIGMA: [[usize; 16]; 10] = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15],
    [14, 10, 4, 8, 9, 15, 13, 6, 1, 12, 0, 2, 11, 7, 5, 3],
    [11, 8, 12, 0, 5, 2, 15, 13, 10, 14, 3, 6, 7, 1, 9, 4],
    [7, 9, 3, 1, 13, 12, 11, 14, 2, 6, 5, 10, 4, 0, 15, 8],
    [9, 0, 5, 7, 2, 4, 10, 15, 14, 1, 11, 12, 6, 8, 3, 13],
    [2, 12, 6, 10, 0, 11, 8, 3, 4, 13, 7, 5, 15, 14, 1, 9],
    [12, 5, 1, 15, 14, 13, 4, 10, 0, 7, 6, 3, 9, 2, 8, 11],
    [13, 11, 7, 14, 12, 1, 3, 9, 5, 0, 15, 4, 8, 6, 2, 10],
    [6, 15, 14, 9, 11, 3, 0, 8, 12, 2, 13, 7, 1, 4, 10, 5],
    [10, 2, 8, 4, 7, 6, 1, 5, 15, 11, 9, 14, 3, 12, 13, 0],
];

const DIGEST: usize = 8;

/// `delivery_key(fqn, content_hash)` of the shared module.
pub fn delivery_key(fqn: &str, content_hash: &str) -> String {
    let digest = blake2b(format!("{fqn}\n{content_hash}").as_bytes());
    digest.iter().map(|b| format!("{b:02x}")).collect()
}

fn blake2b(data: &[u8]) -> [u8; DIGEST] {
    let mut h = IV;
    h[0] ^= 0x0101_0000 ^ DIGEST as u64;
    let blocks = data.len().div_ceil(128).max(1);
    for index in 0..blocks {
        let start = index * 128;
        let end = (start + 128).min(data.len());
        let mut block = [0u8; 128];
        block[..end - start].copy_from_slice(&data[start..end]);
        let last = index + 1 == blocks;
        compress(&mut h, &block, end as u128, last);
    }
    let mut out = [0u8; DIGEST];
    out.copy_from_slice(&h[0].to_le_bytes()[..DIGEST]);
    out
}

fn compress(h: &mut [u64; 8], block: &[u8; 128], counter: u128, last: bool) {
    let m: Vec<u64> = block
        .chunks_exact(8)
        .map(|word| u64::from_le_bytes(word.try_into().unwrap_or([0; 8])))
        .collect();
    let mut v = [0u64; 16];
    v[..8].copy_from_slice(h);
    v[8..].copy_from_slice(&IV);
    v[12] ^= counter as u64;
    v[13] ^= (counter >> 64) as u64;
    if last {
        v[14] = !v[14];
    }
    for s in &SIGMA[..] {
        round(&mut v, &m, s);
    }
    // Rounds 11 and 12 repeat the first two permutations.
    round(&mut v, &m, &SIGMA[0]);
    round(&mut v, &m, &SIGMA[1]);
    for i in 0..8 {
        h[i] ^= v[i] ^ v[i + 8];
    }
}

fn round(v: &mut [u64; 16], m: &[u64], s: &[usize; 16]) {
    const LANES: [[usize; 4]; 8] = [
        [0, 4, 8, 12],
        [1, 5, 9, 13],
        [2, 6, 10, 14],
        [3, 7, 11, 15],
        [0, 5, 10, 15],
        [1, 6, 11, 12],
        [2, 7, 8, 13],
        [3, 4, 9, 14],
    ];
    for (i, [a, b, c, d]) in LANES.iter().enumerate() {
        mix(v, (*a, *b, *c, *d), m[s[2 * i]], m[s[2 * i + 1]]);
    }
}

fn mix(v: &mut [u64; 16], (a, b, c, d): (usize, usize, usize, usize), x: u64, y: u64) {
    v[a] = v[a].wrapping_add(v[b]).wrapping_add(x);
    v[d] = (v[d] ^ v[a]).rotate_right(32);
    v[c] = v[c].wrapping_add(v[d]);
    v[b] = (v[b] ^ v[c]).rotate_right(24);
    v[a] = v[a].wrapping_add(v[b]).wrapping_add(y);
    v[d] = (v[d] ^ v[a]).rotate_right(16);
    v[c] = v[c].wrapping_add(v[d]);
    v[b] = (v[b] ^ v[c]).rotate_right(63);
}

#[cfg(test)]
mod tests {
    use super::{blake2b, delivery_key};

    fn hex(bytes: &[u8]) -> String {
        bytes.iter().map(|b| format!("{b:02x}")).collect()
    }

    /// `hashlib.blake2b(data, digest_size=8).hexdigest()` on Python 3, computed 2026-11-24: an empty
    /// input (one empty block), a short one, one past a block (400 bytes, four blocks).
    #[test]
    fn the_digest_is_python_s() {
        assert_eq!(hex(&blake2b(b"")), "e4a6a0577479b2b4");
        assert_eq!(hex(&blake2b(b"abc")), "d8bb14d833d59559");
        assert_eq!(
            hex(&blake2b("ж".repeat(200).as_bytes())),
            "3c4dd683c2bddac1"
        );
    }

    /// Around the block's edge, where the last block is full, or one byte long.
    #[test]
    fn the_last_block_is_the_one_that_ends_the_input() {
        let a = |n: usize| hex(&blake2b(&vec![b'a'; n]));
        assert_eq!(a(127), "03d6a9be11f3f18a");
        assert_eq!(a(128), "f06643fe9c7e18da");
        assert_eq!(a(129), "e462535bb0c5a299");
        assert_eq!(a(256), "78b03efd0a5ea28b");
    }

    #[test]
    fn the_key_joins_the_name_and_the_version_with_a_line_break() {
        assert_eq!(
            delivery_key("p::knowledge/note/x", "h1"),
            "c7956a178e513646"
        );
    }
}
