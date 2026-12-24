package local.tunes

/**
 * Index math for queue editing, kept free of Android types so it can be unit tested.
 *
 * Vocabulary: a *window index* is an item's index in the player's playlist; the *play order* is the list of
 * window indexes in the order they will play (the shuffle order when shuffle is on, else 0..n-1). The queue
 * screen shows [visible]: the current song first, then what follows. Row 0 (the current song) never moves.
 * The service's move command takes "the song at window A goes to the play-order slot now held by window B".
 */
object QueueEdit {
    /** The rows the queue screen shows: the play order from the current song onwards. */
    fun visible(order: List<Int>, current: Int): List<Int> =
        order.drop(order.indexOf(current).coerceAtLeast(0))

    /** Can row [k] of a [size]-row visible queue be swiped away? The playing row (0) keeps its place. */
    fun canSwipe(k: Int, size: Int) = k in 1 until size

    /** Can row [k] be moved to row [to]? Neither end may be the playing row. */
    fun canMove(k: Int, to: Int, size: Int) = k in 1 until size && to in 1 until size && k != to

    /** The `to` window index for moving visible row [k] to visible row [to], or null when that is not allowed. */
    fun moveTarget(visible: List<Int>, k: Int, to: Int): Int? =
        if (canMove(k, to, visible.size)) visible[to] else null

    /** [list] with the item at [from] moved so it ends up at [to] (preview of a drag, same semantics as the move). */
    fun <T> reordered(list: List<T>, from: Int, to: Int): List<T> {
        if (from !in list.indices || to !in list.indices || from == to) return list
        val out = list.toMutableList()
        out.add(to, out.removeAt(from))
        return out
    }

    /**
     * Undo of a removal when shuffle is on: the song was re-added (so it sits at some slot of [order], the
     * play order now, which contains window [w]) and belongs right after window [pred], the song that played
     * before it. Returns the `to` window for the move command, or null when it is already in the right place.
     * Without shuffle, re-adding at its old window index is exact and needs no move.
     */
    fun restoreTarget(order: List<Int>, w: Int, pred: Int): Int? {
        val from = order.indexOf(w)
        if (from < 0) return null
        val rest = order.filter { it != w }
        val after = rest.indexOf(pred)
        val slot = if (after < 0) rest.size else after + 1   // predecessor gone: end of the queue
        return if (slot == from) null else order[slot.coerceAtMost(order.size - 1)]
    }
}
