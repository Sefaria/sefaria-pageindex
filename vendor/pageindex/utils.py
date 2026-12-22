# spi-vendor: cut-down copy of pageindex/utils.py at the pinned commit (see PIN).
# Only the helpers the markdown path needs are kept; the LLM, PDF and dotenv
# machinery of upstream is removed.
import tiktoken


# spi-vendor: upstream count_tokens used litellm.token_counter; reimplemented with tiktoken o200k_base.
_ENC = None


def count_tokens(text, model=None):
    global _ENC
    if not text:
        return 0
    if _ENC is None:
        _ENC = tiktoken.get_encoding("o200k_base")
    return len(_ENC.encode(text, disallowed_special=()))


def write_node_id(data, node_id=0):
    if isinstance(data, dict):
        data['node_id'] = str(node_id).zfill(4)
        node_id += 1
        for key in list(data.keys()):
            if 'nodes' in key:
                node_id = write_node_id(data[key], node_id)
    elif isinstance(data, list):
        for index in range(len(data)):
            node_id = write_node_id(data[index], node_id)
    return node_id


def reorder_dict(data, key_order):
    if not key_order:
        return data
    return {key: data[key] for key in key_order if key in data}


def format_structure(structure, order=None):
    if not order:
        return structure
    if isinstance(structure, dict):
        if 'nodes' in structure:
            structure['nodes'] = format_structure(structure['nodes'], order)
        if not structure.get('nodes'):
            structure.pop('nodes', None)
        structure = reorder_dict(structure, order)
    elif isinstance(structure, list):
        structure = [format_structure(item, order) for item in structure]
    return structure
