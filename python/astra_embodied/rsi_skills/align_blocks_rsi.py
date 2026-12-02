def run(robo):

    def pick_place(text, target):
        loc = robo.locate(text)
        c = list(loc.center_xyz)
        robo.move_to([c[0], c[1], c[2] + 0.10], arm="left", pitch=45, path="direct")
        robo.move_to(c, arm="left", pitch=45, path="direct")
        g = robo.set_gripper("left", "close")
        assert g.holding, text
        robo.move_to([c[0], c[1], c[2] + 0.10], arm="left", pitch=45, path="direct")
        robo.move_to([target[0], target[1], target[2] + 0.10], arm="left", pitch=45, path="direct")
        robo.move_to(list(target), arm="left", pitch=45, path="direct")
        robo.set_gripper("left", "open")

    pick_place('block 1', (-0.06, 0.0, 0.805))

    pick_place('block 2', (0.0, 0.0, 0.805))

    pick_place('block 3', (0.06, 0.0, 0.805))

    robo.home('both')
