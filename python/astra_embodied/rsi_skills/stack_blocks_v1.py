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

    pick_place('red block', (0.0, 0.05, 0.785))

    pick_place('yellow block', (0.0, 0.05, 0.825))

    pick_place('blue block', (0.0, 0.05, 0.865))

    robo.home('both')
