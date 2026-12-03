from dagda import __version__


def version(request):
    return {"dagda_version": __version__}
