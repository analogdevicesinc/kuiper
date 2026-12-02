"""ASCII mazes. Legend:

    #  wall        .  floor        (space) floor
    S  start       G  goal         o  hole

Every row in a level should be the same width. Keep a border of walls.
Add/edit freely -- the parser turns these straight into geometry.
"""

LEVELS = [
    # 0 -- gentle warm-up, one dead-end pocket.
    """
#########
#S..#...#
#.#.#.#.#
#.#...#.#
#.#####.#
#......G#
#########
""",
    # 1 -- longer route with a hole to dodge near the center.
    """
###########
#S........#
#.#######.#
#.#.....#.#
#.#.###.#.#
#.#.#o#.#.#
#.#.#.#.#.#
#.#...#...#
#.#######.#
#........G#
###########
""",
]
