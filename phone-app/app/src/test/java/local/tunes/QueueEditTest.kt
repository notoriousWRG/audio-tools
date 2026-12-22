package local.tunes

import org.junit.Assert.*
import org.junit.Test

class QueueEditTest {
    @Test fun visibleDropsEarlierSongs() {
        assertEquals(listOf(3, 0, 2), QueueEdit.visible(listOf(1, 3, 0, 2), 3))
        assertEquals(listOf(1, 3, 0, 2), QueueEdit.visible(listOf(1, 3, 0, 2), 1))
        assertEquals(listOf(1, 3), QueueEdit.visible(listOf(1, 3), 9))   // unknown current: show all
    }

    @Test fun playingRowIsNotSwipeable() {
        assertFalse(QueueEdit.canSwipe(0, 4))
        assertTrue(QueueEdit.canSwipe(1, 4))
        assertTrue(QueueEdit.canSwipe(3, 4))
        assertFalse(QueueEdit.canSwipe(4, 4))
    }

    @Test fun moveTargetUsesWindowIndexOfTargetRow() {
        val v = listOf(5, 2, 7, 0)   // shuffled: windows in play order, 5 playing
        assertEquals(0, QueueEdit.moveTarget(v, 1, 3))
        assertEquals(2, QueueEdit.moveTarget(v, 3, 1))
        assertNull(QueueEdit.moveTarget(v, 0, 2))   // cannot lift the playing row
        assertNull(QueueEdit.moveTarget(v, 2, 0))   // cannot go above it
        assertNull(QueueEdit.moveTarget(v, 2, 2))
        assertNull(QueueEdit.moveTarget(v, 1, 4))
    }

    @Test fun reorderedMatchesServiceMove() {
        val v = listOf("a", "b", "c", "d")
        assertEquals(listOf("a", "c", "d", "b"), QueueEdit.reordered(v, 1, 3))
        assertEquals(listOf("a", "d", "b", "c"), QueueEdit.reordered(v, 3, 1))
        assertEquals(v, QueueEdit.reordered(v, 2, 2))
        assertEquals(v, QueueEdit.reordered(v, 2, 9))
    }

    @Test fun restoreAfterPredecessorUnderShuffle() {
        // order after re-adding window 9; it belongs right after window 2
        assertEquals(1, QueueEdit.restoreTarget(listOf(5, 2, 1, 9, 4), 9, 2))   // slot 2 is held by window 1
        assertNull(QueueEdit.restoreTarget(listOf(5, 2, 9, 1, 4), 9, 2))                    // already right
        assertEquals(2, QueueEdit.restoreTarget(listOf(9, 5, 2, 1), 9, 2))                  // item first: moves to slot 2 (after window 2)
    }

    @Test fun restoreWithMissingPredecessorGoesToEnd() {
        assertEquals(4, QueueEdit.restoreTarget(listOf(9, 5, 2, 4), 9, 77))
        assertNull(QueueEdit.restoreTarget(listOf(5, 2, 4, 9), 9, 77))
        assertNull(QueueEdit.restoreTarget(listOf(5, 2), 9, 2))   // item not in order at all
    }
}
