"""Circuit of a resistive layer with electrodes on it: the strips of a row,
or the pads of a grid, read out through the layer."""

import numpy as np

from ..device.geometry import electrode_under, first_edge, source_names

from .device_circuit import DeviceCircuit, resistor


def resistive_row(
    rc_nodes,
    rc_node_width_m,
    length_m,
    sheet_resistance_ohm,
    capacitance_per_area_f_m2,
    strips,
    grounded=None,
    back="0",
    temperature_k=None,
):
    """DeviceCircuit of a resistive layer with strips in contact with it, the
    back of its depleted layer on the node `back`.

    The layer is cut across the strips into RC nodes of one width, each a
    node of the netlist with the capacitance of the depleted layer under it to
    the back; the layer between two neighbours is a resistor. The RC nodes
    under a strip are one node of the netlist, that of the strip, which is read
    out itself.

    rc_nodes : names of the RC nodes, in their order along the row. The current
        induced on an RC node flows into its node.
    rc_node_width_m : width of an RC node, across the strips [m].
    length_m : length of the strips and of the layer along them [m].
    sheet_resistance_ohm : resistance of a square of the layer [Ohm].
    capacitance_per_area_f_m2 : capacitance of the depleted layer per area
        [F / m^2].
    strips : for each strip, by its name, the numbers (from 0) of the first
        and of the last RC node under it.
    grounded : the same for each contact on the layer that is held on ground
        and not read out; none if not given.
    back : node at the back of the depleted layer, as planar_circuit takes
        it: ground "0", or "undepleted", shared with the undepleted layer.
    temperature_k : temperature of the layer, as resistor takes it.

    The layer ends open at both ends of the row. A positive current flows
    into the RC node.
    """
    rc_nodes = list(rc_nodes)
    if len(set(rc_nodes)) != len(rc_nodes):
        raise ValueError("Two RC nodes of the row have one name")
    node = [f"layer_{name}" for name in rc_nodes]
    for strip, (first, last) in strips.items():
        if not 0 <= first <= last < len(rc_nodes):
            raise ValueError(
                f"The strip {strip} lies on the RC nodes {first} to {last}, and "
                f"the row has the RC nodes 0 to {len(rc_nodes) - 1}"
            )
        for number in range(first, last + 1):
            if not node[number].startswith("layer_"):
                raise ValueError(f"Two strips lie on the RC node {rc_nodes[number]}")
            node[number] = f"{strip}_pad"
    for contact, (first, last) in (grounded or {}).items():
        if not 0 <= first <= last < len(rc_nodes):
            raise ValueError(
                f"The contact {contact} lies on the RC nodes {first} to {last}, and "
                f"the row has the RC nodes 0 to {len(rc_nodes) - 1}"
            )
        for number in range(first, last + 1):
            if not node[number].startswith("layer_"):
                raise ValueError(f"Two contacts lie on the RC node {rc_nodes[number]}")
            node[number] = "0"

    if not strips and "0" not in node:
        raise ValueError("The resistive layer needs a DC path through a grounded contact or a directly connected readout")

    capacitance_f = capacitance_per_area_f_m2 * rc_node_width_m * length_m
    # from the middle of an RC node to the middle of the next one; a strip begins
    # at the edge of its first RC node, half an RC node from the middle of a neighbour
    square_ohm = sheet_resistance_ohm / length_m
    lines = []
    for number, name in enumerate(rc_nodes):
        # a grounded RC node has its depleted layer between the ground and the
        # back too; on a back that is the ground it is shorted, and left out
        if node[number] != "0" or back != "0":
            lines.append(f"Clayer_{name} {node[number]} {back} {capacitance_f:.9g}")
        if number + 1 == len(rc_nodes) or node[number] == node[number + 1]:
            continue
        on_strips = sum(
            not here.startswith("layer_") for here in node[number : number + 2]
        )
        width_m = rc_node_width_m * (1 - on_strips / 2)
        if width_m > 0:
            lines.append(
                resistor(
                    f"Rlayer_{name}",
                    node[number],
                    node[number + 1],
                    square_ohm * width_m,
                    temperature_k,
                )
            )
        else:
            raise ValueError(
                f"The strips on the RC nodes {name} and {rc_nodes[number + 1]} touch"
            )
    return DeviceCircuit(
        lines=tuple(lines),
        sources={name: (back, node[number]) for number, name in enumerate(rc_nodes)},
        outputs={strip: f"{strip}_pad" for strip in strips},
    )


def _inside(span, counts):
    """Refuse a span (x_first, x_last, y_first, y_last) not wholly on the
    RC nodes of the layer."""
    x_first, x_last, y_first, y_last = span
    if not (0 <= x_first <= x_last < counts[0] and 0 <= y_first <= y_last < counts[1]):
        raise ValueError(
            f"A contact lies on the RC nodes {x_first} to {x_last} by {y_first} to "
            f"{y_last}, and the layer has {counts[0]} by {counts[1]} RC nodes"
        )


def _on(node, spans, name, counts):
    """Give the RC nodes inside each span (x_first, x_last, y_first, y_last) the
    node `name`; an RC node may lie under one contact only."""
    for x_first, x_last, y_first, y_last in spans:
        _inside((x_first, x_last, y_first, y_last), counts)
        for i in range(x_first, x_last + 1):
            for j in range(y_first, y_last + 1):
                if not node[i][j].startswith("layer_"):
                    raise ValueError(f"Two contacts lie on the RC node {i}, {j}")
                node[i][j] = name


def resistive_grid(
    rc_nodes,
    counts,
    widths_m,
    sheet_resistance_ohm,
    capacitance_per_area_f_m2,
    pads,
    coupling_per_area_f_m2=None,
    grounded=None,
    back="0",
    temperature_k=None,
):
    """DeviceCircuit of a resistive layer cut into a grid of RC nodes, with pads
    that are read out, the back of its depleted layer on the node `back`.

    rc_nodes : names of the RC nodes; the RC node number i along x and j along y is
        rc_nodes[i * counts[1] + j]. The current induced on an RC node flows into
        its node.
    counts : numbers of RC nodes along x and along y.
    widths_m : widths of an RC node along x and along y [m].
    sheet_resistance_ohm : resistance of a square of the layer [Ohm].
    capacitance_per_area_f_m2 : capacitance of the depleted layer per area
        [F / m^2].
    pads : for each pad, by its name, the numbers (from 0) of its first and
        last RC node along x and of its first and last RC node along y. A direct contact can instead
        cover an explicit frozenset of cells (i, j) on the same metal.
    coupling_per_area_f_m2 : capacitance per area [F / m^2] between the layer
        and a pad that lies on a dielectric; the layer goes on under the pad.
        Not given, the pads are in contact with the layer, and the RC nodes
        under a pad are one node.
    grounded : for each contact on the layer that is held on ground and not
        read out, by its name, the list of its rectangles, each as a pad.
    back : node at the back of the depleted layer, as planar_circuit takes
        it: ground "0", or "undepleted", shared with the undepleted layer.
    temperature_k : temperature of the layer, as resistor takes it.

    The layer ends open at its four sides. A positive current flows into the
    RC node.
    """
    rc_nodes = list(rc_nodes)
    if len(rc_nodes) != counts[0] * counts[1] or len(set(rc_nodes)) != len(rc_nodes):
        raise ValueError(
            f"{len(set(rc_nodes))} names for the {counts[0]} by {counts[1]} RC nodes of the layer"
        )
    node = [
        [f"layer_{rc_nodes[i * counts[1] + j]}" for j in range(counts[1])]
        for i in range(counts[0])
    ]
    for spans in (grounded or {}).values():
        _on(node, spans, "0", counts)
    under = {}
    for pad, span in pads.items():
        if coupling_per_area_f_m2 is None:
            if isinstance(span, frozenset):
                if not span:
                    raise ValueError(f"No RC cell touches the contact {pad}")
                _on(node, ((i, i, j, j) for i, j in span), f"{pad}_pad", counts)
            else:
                _on(node, [span], f"{pad}_pad", counts)
        else:
            _inside(span, counts)
            x_first, x_last, y_first, y_last = span
            for i in range(x_first, x_last + 1):
                for j in range(y_first, y_last + 1):
                    if (i, j) in under:
                        raise ValueError(f"Two pads lie over the RC node {i}, {j}")
                    under[i, j] = pad

    if (coupling_per_area_f_m2 is not None or not pads) and not any("0" in row for row in node):
        raise ValueError("The resistive layer needs a DC path through a grounded contact or a directly connected readout")

    area_m2 = widths_m[0] * widths_m[1]
    lines = []
    for i in range(counts[0]):
        for j in range(counts[1]):
            name = rc_nodes[i * counts[1] + j]
            here = node[i][j]
            if here != "0" or back != "0":
                lines.append(
                    f"Clayer_{name} {here} {back} {capacitance_per_area_f_m2 * area_m2:.9g}"
                )
            if (i, j) in under:
                if here == "0":
                    raise ValueError(f"A pad lies over the grounded RC node {i}, {j}")
                lines.append(
                    f"Cpad_{name} {here} {under[i, j]}_port "
                    f"{coupling_per_area_f_m2 * area_m2:.9g}"
                )
            # to the next RC node along x, then along y: squares in series
            for axis, (k, m) in enumerate(((i + 1, j), (i, j + 1))):
                if k == counts[0] or m == counts[1] or node[k][m] == here:
                    continue
                there = node[k][m]
                on_contacts = sum(not end.startswith("layer_") for end in (here, there))
                if on_contacts == 2:
                    raise ValueError(
                        f"The contacts on the RC nodes {i}, {j} and {k}, {m} touch"
                    )
                squares = widths_m[axis] / widths_m[1 - axis] * (1 - on_contacts / 2)
                lines.append(
                    resistor(
                        f"R{'xy'[axis]}layer_{name}",
                        here,
                        there,
                        sheet_resistance_ohm * squares,
                        temperature_k,
                    )
                )
    return DeviceCircuit(
        lines=tuple(lines),
        sources={
            rc_nodes[i * counts[1] + j]: (back, node[i][j])
            for i in range(counts[0])
            for j in range(counts[1])
        },
        outputs={
            pad: f"{pad}_pad" if coupling_per_area_f_m2 is None else f"{pad}_port"
            for pad in pads
        },
    )


def outside_opening(counts, size_um, radius_um):
    """Cells under one metal surrounding a centred, circular opening."""
    nx, ny = counts
    width, length = size_um
    if not 0 < radius_um <= min(width, length) / 2:
        raise ValueError("The opening radius must be positive and fit within the electrode")
    cells = frozenset(
        (i, j)
        for i in range(nx)
        for j in range(ny)
        if ((i + 0.5 - nx / 2) * width / nx) ** 2
        + ((j + 0.5 - ny / 2) * length / ny) ** 2 >= radius_um**2
    )
    if not cells or len(cells) == nx * ny:
        raise ValueError("The grid must resolve both the opening and its metal contact")
    return cells


def electrode_grid(electrode, counts, size_um, contact, sheet_ohm, depleted_f, back, temperature_k):
    """One isolated, directly read sheet. Its entire capacitance is depleted_f [F]."""
    width, length = size_um
    nx, ny = counts
    return resistive_grid(
        source_names(electrode, nx * ny),
        counts,
        (width * 1e-6 / nx, length * 1e-6 / ny),
        sheet_ohm,
        depleted_f / (width * length * 1e-12),
        {electrode: contact},
        back=back,
        temperature_k=temperature_k,
    )


def _along(here_um, length_um, pitch_um, count, axis):
    """Parts of a charge at here_um that go to the RC nodes of one axis, by the
    number of the RC node: `count` RC nodes at pitch_um, centred on length_um."""
    first_edge = (length_um - count * pitch_um) / 2
    last_edge = first_edge + count * pitch_um
    if not first_edge <= here_um <= last_edge:
        raise ValueError(
            f"The point lies at {axis} = {here_um} um, and the RC nodes of the "
            f"layer reach from {first_edge} to {last_edge} um"
        )
    return _linear((here_um - first_edge) / pitch_um - 0.5, count)


def _linear(place, count):
    """Linear weights in grid steps measured from the first site."""
    if place <= 0:
        return {0: 1.0}
    if place >= count - 1:
        return {count - 1: 1.0}
    number = int(np.floor(place))
    to_next = place - number
    if to_next == 0:
        return {number: 1.0}
    return {number: 1 - to_next, number + 1: to_next}


def electrode_shares(device, point_um, electrode=None):
    """A step already weighted for electrode, or one test pulse in its pitch cell."""
    rc = device.electrode_rc
    x, y = point_um
    if not (0 <= x <= device.l_x and 0 <= y <= device.l_y):
        raise ValueError(f"Point {point_um} um lies outside the device")
    if device.is_strip:
        if electrode is None:
            i, _ = electrode_under(x, y, device)
            row = next((r for r, (a, b) in enumerate(rc["y_um"]) if a <= y <= b), None)
            if row is None or not 0 <= i < device.x_ele_num:
                raise ValueError(f"No strip at {point_um} um")
            electrode = row * device.x_ele_num + i
        low, high = rc["y_um"][electrode // device.x_ele_num]
        if not low <= y <= high:
            raise ValueError(f"y = {y} um outside strip interval [{low}, {high}] um")
        n = rc["segments"]
        weights = _linear((y - low) / (high - low) * n, n + 1)
        return {electrode * (n + 1) + k: part for k, part in weights.items()}

    if electrode is None:
        i, j = electrode_under(x, y, device)
        if not (0 <= i < device.x_ele_num and 0 <= j < device.y_ele_num):
            raise ValueError(f"No electrode at {point_um} um")
        electrode = i * device.y_ele_num + j
    column, row = divmod(electrode, device.y_ele_num)
    nx, ny = rc["grid"]
    x0 = first_edge(device.l_x, device.p_x, device.x_ele_num) + column * device.p_x
    y0 = first_edge(device.l_y, device.p_y, device.y_ele_num) + row * device.p_y
    if not x0 <= x <= x0 + device.p_x or not y0 <= y <= y0 + device.p_y:
        raise ValueError(f"Cannot localize induction on electrode {electrode} from outside its cell at {point_um} um")
    wx = _linear((x - x0) * nx / device.p_x - 0.5, nx)
    wy = _linear((y - y0) * ny / device.p_y - 0.5, ny)
    return {electrode * nx * ny + i * ny + j: a * b for i, a in wx.items() for j, b in wy.items()}


def shares(my_d, point_um):
    """Parts of a charge on the point (x, y) [um] that go to the RC nodes of the
    resistive layer of the device.

    my_d : the Detector. Its electrodes are the RC nodes: x_ele_num of them at
        p_x along x and y_ele_num at p_y along y, centred on the device.
    point_um : x and y [um], 0 <= x <= l_x and 0 <= y <= l_y; x alone for a
        point on the middle line, y = l_y / 2.

    Returns the parts, which add up to 1, by the number of the RC node,
    i * y_ele_num + j for the RC node number i along x and j along y, from 0, as
    electrode_names orders them. Along each axis a point between the middles
    of two RC nodes is shared between them linearly, the nearer one taking more;
    one beyond the middle of the outermost RC node goes to that RC node alone. The
    parts of the two axes are multiplied. An RC node that takes nothing is left
    out. A point off the RC nodes raises ValueError.
    """
    point = np.atleast_1d(np.asarray(point_um, dtype=np.float64))
    x_um = float(point[0])
    y_um = float(point[1]) if len(point) > 1 else float(my_d.l_y) / 2
    if getattr(my_d, "electrode_rc", None) is not None:
        return electrode_shares(my_d, (x_um, y_um))
    along_x = _along(x_um, float(my_d.l_x), float(my_d.p_x), int(my_d.x_ele_num), "x")
    along_y = _along(y_um, float(my_d.l_y), float(my_d.p_y), int(my_d.y_ele_num), "y")
    return {
        i * int(my_d.y_ele_num) + j: part_x * part_y
        for i, part_x in along_x.items()
        for j, part_y in along_y.items()
    }
