/// A dense set for a fixed range of mesh face or edge IDs. Reading a new
/// child outside the original range always returns false.
pub(crate) struct IndexMask(Vec<u64>);

impl IndexMask {
    pub(crate) fn new(count: usize) -> Self {
        Self(vec![0; count.div_ceil(64)])
    }

    #[inline]
    pub(crate) fn contains(&self, id: u32) -> bool {
        self.0
            .get(id as usize / 64)
            .is_some_and(|word| word & (1 << (id % 64)) != 0)
    }

    #[inline]
    pub(crate) fn insert(&mut self, id: u32) -> bool {
        let slot = &mut self.0[id as usize / 64];
        let mask = 1u64 << (id % 64);
        let added = *slot & mask == 0;
        *slot |= mask;
        added
    }
}
